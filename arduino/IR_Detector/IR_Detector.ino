/*
 * IR_Detector — ESP32-S3 OPT101 multi-frequency amplitude extractor
 *
 * Continuous ADC (DMA) at 32 kHz → 512-sample blocks → mean removal →
 * four Goertzel detectors on exact DFT bins → smooth → normalize → CSV.
 *
 * Target: Arduino-ESP32 3.x + ESP-IDF continuous ADC (esp_adc/adc_continuous.h).
 * Do not use analogRead() in the acquisition path.
 */

#include <math.h>
#include "esp_adc/adc_continuous.h"
#include "esp_err.h"

// --- PCB pin map: must be an ADC1-capable GPIO on ESP32-S3 ---
const uint8_t detectorPin = 1;  // e.g. GPIO1 = ADC1_CH0 — change for PCB

// Set to 0 for a slower human-readable diagnostic dump instead of CSV.
#define OUTPUT_CSV 1

constexpr uint32_t SAMPLE_RATE = 32000;
constexpr size_t BLOCK_SIZE = 512;
constexpr float FILTER_ALPHA = 0.2f;
constexpr float TOTAL_EPS = 1e-3f;  // reject normalization when total is tiny

constexpr float TARGET_FREQUENCIES[4] = {
    1000.0f,
    1500.0f,
    2250.0f,
    3250.0f,
};

// Fs/N = 62.5 Hz → bins 16, 24, 36, 52 land exactly on the emitter tones.
constexpr int TARGET_BINS[4] = {16, 24, 36, 52};

constexpr int ADC_NEAR_ZERO = 16;       // counts (12-bit)
constexpr int ADC_NEAR_FULL = 4095 - 16;
constexpr uint32_t DIAG_INTERVAL_MS = 2000;
constexpr uint32_t HUMAN_INTERVAL_MS = 500;

// ESP32-S3 digital ADC result is 4 bytes (TYPE2 / SOC_ADC_DIGI_RESULT_BYTES).
constexpr size_t BYTES_PER_CONV = SOC_ADC_DIGI_RESULT_BYTES;
constexpr size_t FRAME_BYTES = BLOCK_SIZE * BYTES_PER_CONV;
constexpr size_t STORE_BUF_BYTES = FRAME_BYTES * 4;

static adc_continuous_handle_t adcHandle = nullptr;
static adc_unit_t adcUnit = ADC_UNIT_1;
static adc_channel_t adcChannel = ADC_CHANNEL_0;

// Static buffers — no heap traffic in the processing path.
static uint8_t dmaRaw[FRAME_BYTES];
static float sampleBlock[BLOCK_SIZE];

static float goertzelCoeff[4];
// Precomputed 2*cos(2π k / N); sin not needed for magnitude form used below.

static float rawAmplitude[4];
static float filteredAmplitude[4];
static float normalized[4];

static volatile uint32_t dmaOverflowCount = 0;
static uint32_t incompleteFrameCount = 0;
static uint32_t nearZeroCount = 0;
static uint32_t nearFullCount = 0;
static uint32_t blocksProcessed = 0;
static uint32_t lastDiagMs = 0;
static uint32_t lastHumanMs = 0;
static bool csvHeaderPrinted = false;

// ---------------------------------------------------------------------------
// Goertzel
// ---------------------------------------------------------------------------

static void precomputeGoertzelCoeffs() {
  for (int i = 0; i < 4; i++) {
    // Exact-bin form: ω = 2π k / N
    const float w = 2.0f * (float)M_PI * (float)TARGET_BINS[i] / (float)BLOCK_SIZE;
    goertzelCoeff[i] = 2.0f * cosf(w);
  }
}

// Magnitude of the DFT bin (proportional to sinusoid amplitude).
static float goertzelMagnitude(const float *x, float coeff) {
  float s0 = 0.0f;
  float s1 = 0.0f;
  float s2 = 0.0f;
  for (size_t n = 0; n < BLOCK_SIZE; n++) {
    s0 = x[n] + coeff * s1 - s2;
    s2 = s1;
    s1 = s0;
  }
  // |X(k)| ≈ sqrt(s1^2 + s2^2 - coeff*s1*s2)
  const float power = s1 * s1 + s2 * s2 - coeff * s1 * s2;
  return (power > 0.0f) ? sqrtf(power) : 0.0f;
}

// ---------------------------------------------------------------------------
// ADC continuous (DMA)
// ---------------------------------------------------------------------------

static bool IRAM_ATTR onPoolOverflow(adc_continuous_handle_t handle,
                                     const adc_continuous_evt_data_t *edata,
                                     void *user_data) {
  (void)handle;
  (void)edata;
  (void)user_data;
  dmaOverflowCount++;
  return false;
}

static bool initContinuousAdc() {
  esp_err_t err = adc_continuous_io_to_channel(detectorPin, &adcUnit, &adcChannel);
  if (err != ESP_OK) {
    Serial.printf("FAIL: GPIO %u is not a valid ADC pin (%s)\n",
                  detectorPin, esp_err_to_name(err));
    return false;
  }
  if (adcUnit != ADC_UNIT_1) {
    Serial.printf("FAIL: GPIO %u maps to ADC2; continuous mode needs ADC1\n",
                  detectorPin);
    return false;
  }

  adc_continuous_handle_cfg_t handleCfg = {};
  handleCfg.max_store_buf_size = STORE_BUF_BYTES;
  handleCfg.conv_frame_size = FRAME_BYTES;
  err = adc_continuous_new_handle(&handleCfg, &adcHandle);
  if (err != ESP_OK) {
    Serial.printf("FAIL: adc_continuous_new_handle: %s\n", esp_err_to_name(err));
    return false;
  }

  // Full-scale ≈ 0–3.3 V (DB_12 on IDF 5.1+; DB_11 alias on older headers).
  adc_digi_pattern_config_t pattern = {};
#if defined(ADC_ATTEN_DB_12)
  pattern.atten = ADC_ATTEN_DB_12;
#else
  pattern.atten = ADC_ATTEN_DB_11;
#endif
  pattern.channel = adcChannel;
  pattern.unit = adcUnit;
  pattern.bit_width = ADC_BITWIDTH_12;

  adc_continuous_config_t digCfg = {};
  digCfg.pattern_num = 1;
  digCfg.adc_pattern = &pattern;
  digCfg.sample_freq_hz = SAMPLE_RATE;
  digCfg.conv_mode = ADC_CONV_SINGLE_UNIT_1;
  digCfg.format = ADC_DIGI_OUTPUT_FORMAT_TYPE2;
  err = adc_continuous_config(adcHandle, &digCfg);
  if (err != ESP_OK) {
    Serial.printf("FAIL: adc_continuous_config: %s\n", esp_err_to_name(err));
    return false;
  }

  adc_continuous_evt_cbs_t cbs = {};
  cbs.on_pool_ovf = onPoolOverflow;
  err = adc_continuous_register_event_callbacks(adcHandle, &cbs, nullptr);
  if (err != ESP_OK) {
    Serial.printf("FAIL: adc event callbacks: %s\n", esp_err_to_name(err));
    return false;
  }

  err = adc_continuous_start(adcHandle);
  if (err != ESP_OK) {
    Serial.printf("FAIL: adc_continuous_start: %s\n", esp_err_to_name(err));
    return false;
  }

  Serial.printf("ADC continuous OK: GPIO %u (ADC1 CH%u), %u Hz, block %u\n",
                detectorPin, (unsigned)adcChannel, SAMPLE_RATE,
                (unsigned)BLOCK_SIZE);
  return true;
}

// Read exactly one 512-sample block from DMA into sampleBlock[] as floats.
static bool readBlock(uint16_t &minAdc, uint16_t &maxAdc, float &meanAdc) {
  uint32_t bytesRead = 0;
  esp_err_t err = adc_continuous_read(adcHandle, dmaRaw, FRAME_BYTES, &bytesRead,
                                      1000 /* ms */);
  if (err != ESP_OK) {
    return false;
  }
  if (bytesRead != FRAME_BYTES) {
    incompleteFrameCount++;
    return false;
  }

  minAdc = 4095;
  maxAdc = 0;
  double sum = 0.0;

  for (size_t i = 0; i < BLOCK_SIZE; i++) {
    const adc_digi_output_data_t *pkg =
        reinterpret_cast<const adc_digi_output_data_t *>(&dmaRaw[i * BYTES_PER_CONV]);
    uint16_t raw = pkg->type2.data;
    // 12-bit path; mask in case unused bits appear.
    raw &= 0x0FFF;

    sampleBlock[i] = (float)raw;
    if (raw < minAdc) {
      minAdc = raw;
    }
    if (raw > maxAdc) {
      maxAdc = raw;
    }
    sum += (double)raw;

    if (raw <= ADC_NEAR_ZERO) {
      nearZeroCount++;
    }
    if (raw >= ADC_NEAR_FULL) {
      nearFullCount++;
    }
  }

  meanAdc = (float)(sum / (double)BLOCK_SIZE);
  return true;
}

// ---------------------------------------------------------------------------
// DSP pipeline
// ---------------------------------------------------------------------------

static void processBlock(uint16_t minAdc, uint16_t maxAdc, float meanAdc) {
  for (size_t i = 0; i < BLOCK_SIZE; i++) {
    sampleBlock[i] -= meanAdc;
  }

  for (int i = 0; i < 4; i++) {
    rawAmplitude[i] = goertzelMagnitude(sampleBlock, goertzelCoeff[i]);
    filteredAmplitude[i] +=
        FILTER_ALPHA * (rawAmplitude[i] - filteredAmplitude[i]);
  }

  float total =
      filteredAmplitude[0] + filteredAmplitude[1] + filteredAmplitude[2] +
      filteredAmplitude[3];

  if (total < TOTAL_EPS) {
    for (int i = 0; i < 4; i++) {
      normalized[i] = 0.0f;
    }
  } else {
    for (int i = 0; i < 4; i++) {
      normalized[i] = filteredAmplitude[i] / total;
    }
  }

  // LED1=top, LED2=right, LED3=bottom, LED4=left
  const float xSignal = normalized[1] - normalized[3];
  const float ySignal = normalized[0] - normalized[2];
  const uint16_t p2p = (uint16_t)(maxAdc - minAdc);

  const uint32_t now = millis();

#if OUTPUT_CSV
  if (!csvHeaderPrinted) {
    Serial.println(
        F("millis,A1,A2,A3,A4,F1,F2,F3,F4,N1,N2,N3,N4,X,Y,total,"
          "minADC,maxADC,meanADC,p2pADC"));
    csvHeaderPrinted = true;
  }
  Serial.printf(
      "%lu,"
      "%.3f,%.3f,%.3f,%.3f,"
      "%.3f,%.3f,%.3f,%.3f,"
      "%.4f,%.4f,%.4f,%.4f,"
      "%.4f,%.4f,%.3f,"
      "%u,%u,%.1f,%u\n",
      (unsigned long)now,
      rawAmplitude[0], rawAmplitude[1], rawAmplitude[2], rawAmplitude[3],
      filteredAmplitude[0], filteredAmplitude[1], filteredAmplitude[2],
      filteredAmplitude[3], normalized[0], normalized[1], normalized[2],
      normalized[3], xSignal, ySignal, total, minAdc, maxAdc, meanAdc, p2p);
#else
  if (now - lastHumanMs >= HUMAN_INTERVAL_MS) {
    lastHumanMs = now;
    Serial.println(F("--- IR detector ---"));
    Serial.printf("A  %.1f  %.1f  %.1f  %.1f\n", rawAmplitude[0],
                  rawAmplitude[1], rawAmplitude[2], rawAmplitude[3]);
    Serial.printf("F  %.1f  %.1f  %.1f  %.1f\n", filteredAmplitude[0],
                  filteredAmplitude[1], filteredAmplitude[2],
                  filteredAmplitude[3]);
    Serial.printf("N  %.3f %.3f %.3f %.3f  sum=%.3f\n", normalized[0],
                  normalized[1], normalized[2], normalized[3],
                  normalized[0] + normalized[1] + normalized[2] +
                      normalized[3]);
    Serial.printf("X=%.3f Y=%.3f total=%.1f\n", xSignal, ySignal, total);
    Serial.printf("ADC min=%u max=%u mean=%.1f p2p=%u\n", minAdc, maxAdc,
                  meanAdc, p2p);
  }
#endif

  blocksProcessed++;

  if (now - lastDiagMs >= DIAG_INTERVAL_MS) {
    lastDiagMs = now;
    const uint32_t ovf = dmaOverflowCount;
    if (ovf || incompleteFrameCount || nearZeroCount || nearFullCount) {
      Serial.printf(
          "#diag blocks=%lu ovf=%lu incomplete=%lu near0=%lu nearFS=%lu\n",
          (unsigned long)blocksProcessed, (unsigned long)ovf,
          (unsigned long)incompleteFrameCount, (unsigned long)nearZeroCount,
          (unsigned long)nearFullCount);
    }
  }
}

// ---------------------------------------------------------------------------

void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println();
  Serial.println(F("IR detector"));
  Serial.printf("Targets: %.0f / %.0f / %.0f / %.0f Hz (bins %d/%d/%d/%d)\n",
                TARGET_FREQUENCIES[0], TARGET_FREQUENCIES[1],
                TARGET_FREQUENCIES[2], TARGET_FREQUENCIES[3], TARGET_BINS[0],
                TARGET_BINS[1], TARGET_BINS[2], TARGET_BINS[3]);

  for (int i = 0; i < 4; i++) {
    filteredAmplitude[i] = 0.0f;
  }

  precomputeGoertzelCoeffs();

  if (!initContinuousAdc()) {
    Serial.println(F("ADC init failed — halt."));
    while (true) {
      delay(1000);
    }
  }

#if OUTPUT_CSV
  Serial.println(F("CSV mode (OUTPUT_CSV=1). Header follows first block."));
#else
  Serial.println(F("Human-readable mode (OUTPUT_CSV=0)."));
#endif
}

void loop() {
  uint16_t minAdc = 0;
  uint16_t maxAdc = 0;
  float meanAdc = 0.0f;

  if (!readBlock(minAdc, maxAdc, meanAdc)) {
    return;
  }
  processBlock(minAdc, maxAdc, meanAdc);
}
