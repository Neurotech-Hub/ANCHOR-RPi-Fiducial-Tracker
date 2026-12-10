/*
 * IR_Detector_v2 — ESP32-S3 TDMA IR amplitude extractor
 *
 * Pairs with IR_Emitter_v2. Frame (42 ms, ~24 Hz): SYNC (all LEDs, 3 kHz,
 * 6 ms), 1 ms gap, then 6 LED slots (4 kHz, 4 ms on + 1 ms dark each) and
 * one dark slot used as the noise / ambient floor.
 *
 *   1. Continuous ADC (DMA) at 32 kHz into a ring buffer.
 *   2. Every 32 samples (1 ms), Goertzel at 3 kHz and 4 kHz. A run of blocks
 *      where 3 kHz is strong and dominates 4 kHz is the SYNC burst; its
 *      centre gives the frame start (within ~0.5 ms).
 *   3. Slot windows are at fixed sample offsets from the frame start. Each LED
 *      amplitude is a 64-sample Goertzel at 4 kHz in the middle of its slot,
 *      minus the same measurement in the dark slot.
 *   4. Output one CSV row per frame: millis,F1..F6 (EMA of amplitude in ADC
 *      counts, one value per LED).
 *
 * Because only one LED is on at a time, a single visible LED is enough: SYNC
 * is emitted by every LED, and its slot index follows from timing.
 *
 * Timing constants here MUST match IR_Emitter_v2.
 * Pair with ir_tracking_gui_v2 (``python -m ir_tracking_gui_v2``).
 *
 * Slot order F1..F6 maps to ring diodes (ANCHOR_IR-ring_v1-0):
 *   F1=D1, F2=D8, F3=D4, F4=D9, F5=D7, F6=D10
 * Detector-facing: D10 north, then CW D1, D8, D4, D9, D7 (50 mm radius).
 *
 * Target: Arduino-ESP32 3.x + ESP-IDF continuous ADC (esp_adc/adc_continuous.h).
 * Do not use analogRead() in the acquisition path.
 */

#include <math.h>
#include "esp_adc/adc_continuous.h"
#include "esp_err.h"

// --- PCB pin map: must be an ADC1-capable GPIO on ESP32-S3 ---
// Seeed XIAO ESP32-S3: silk D0/A0 = GPIO1, D1/A1 = GPIO2, D2/A2 = GPIO3, ...
// Scope/TP6 on D1/A1 → use GPIO 2 (not 1).
const uint8_t detectorPin = 2;

constexpr uint32_t SAMPLE_RATE = 32000;
constexpr int NUM_LEDS = 6;
constexpr int NUM_SLOTS = NUM_LEDS + 1;  // LED slots + dark slot

// --- Frame timing in samples (1 ms = 32 samples) ---
constexpr uint32_t SYNC_SAMPLES = 192;    // 6 ms
constexpr uint32_t GAP_SAMPLES = 32;      // 1 ms
constexpr uint32_t SLOT_SAMPLES = 128;    // 4 ms carrier on
constexpr uint32_t GUARD_SAMPLES = 32;    // 1 ms dark
constexpr uint32_t STRIDE_SAMPLES = SLOT_SAMPLES + GUARD_SAMPLES;  // 160
constexpr uint32_t FRAME_SAMPLES =
    SYNC_SAMPLES + GAP_SAMPLES + NUM_SLOTS * STRIDE_SAMPLES;       // 1344
// Process once the last (dark) slot window has been captured, with margin.
constexpr uint32_t FRAME_READY_SAMPLES = FRAME_SAMPLES - GUARD_SAMPLES;

// Measurement window: 64 samples (2 ms) centred in the 4 ms slot.
constexpr uint32_t WIN_OFFSET_SAMPLES = 32;
constexpr size_t WIN_N = 64;

// --- Coarse (sync) detection ---
constexpr size_t COARSE_N = 32;       // 1 ms block → 1 kHz bins
constexpr int SYNC_BIN = 3;           // 3 kHz in a 32-sample block
constexpr int DATA_BIN_COARSE = 4;    // 4 kHz in a 32-sample block
constexpr int DATA_BIN_WIN = 8;       // 4 kHz in a 64-sample window
constexpr float SYNC_MIN_AMP = 8.0f;      // ADC counts (tune for your gain)
constexpr float SYNC_DOMINANCE = 2.0f;    // 3 kHz must beat 4 kHz by this ratio
constexpr uint32_t SYNC_MIN_BLOCKS = 4;   // nominal run is 6 blocks
constexpr uint32_t SYNC_MAX_BLOCKS = 9;

// Per-frame EMA on F1..F6. At ~24 Hz, alpha=0.18 → τ ≈ 0.25 s.
// Primary smoother lives here; GUI only lightly polishes (avoid cascade lag).
constexpr float FILTER_ALPHA = 0.18f;
constexpr uint32_t DIAG_INTERVAL_MS = 2000;
constexpr uint32_t NOSYNC_WARN_MS = 500;

constexpr int ADC_NEAR_ZERO = 16;         // counts (12-bit)
constexpr int ADC_NEAR_FULL = 4095 - 16;

// ESP32-S3 digital ADC result is 4 bytes (TYPE2 / SOC_ADC_DIGI_RESULT_BYTES).
constexpr size_t BYTES_PER_CONV = SOC_ADC_DIGI_RESULT_BYTES;
constexpr size_t READ_SAMPLES = 256;
constexpr size_t FRAME_BYTES = READ_SAMPLES * BYTES_PER_CONV;
constexpr size_t STORE_BUF_BYTES = FRAME_BYTES * 8;

constexpr uint32_t RING_SIZE = 8192;      // power of two (256 ms)
constexpr uint32_t RING_MASK = RING_SIZE - 1;

static adc_continuous_handle_t adcHandle = nullptr;
static adc_unit_t adcUnit = ADC_UNIT_1;
static adc_channel_t adcChannel = ADC_CHANNEL_0;

static uint8_t dmaRaw[FRAME_BYTES];
static uint16_t ring[RING_SIZE];
static uint32_t totalSamples = 0;   // absolute index of the next sample
static uint32_t nextBlock = 0;      // next 32-sample block to analyse

static float coeffSync32 = 0.0f;
static float coeffData32 = 0.0f;
static float coeffData64 = 0.0f;

// Sync run tracking
static uint32_t runLen = 0;
static uint32_t runStartBlock = 0;
static uint32_t runLastBlock = 0;
static float runPeak = 0.0f;

// Pending frame
static bool framePending = false;
static uint32_t frameStart = 0;

static float filteredAmplitude[NUM_LEDS];
static bool haveFiltered = false;

static float lastSyncAmp = 0.0f;
static float lastFloor = 0.0f;
static uint32_t framesProcessed = 0;
static uint32_t lastSyncMs = 0;
static uint32_t lastDiagMs = 0;
static bool csvHeaderPrinted = false;

static volatile uint32_t dmaOverflowCount = 0;
static uint32_t incompleteFrameCount = 0;
static uint32_t nearZeroCount = 0;
static uint32_t nearFullCount = 0;

// ---------------------------------------------------------------------------
// Goertzel over the ring buffer
// ---------------------------------------------------------------------------

static float goertzelCoeff(int bin, size_t n) {
  return 2.0f * cosf(2.0f * (float)M_PI * (float)bin / (float)n);
}

// Mean-removed Goertzel magnitude of n samples starting at absolute index
// `start`, scaled to sinusoid amplitude in ADC counts (2|X|/N).
static float ringGoertzelAmp(uint32_t start, size_t n, float coeff) {
  float mean = 0.0f;
  for (size_t i = 0; i < n; i++) {
    mean += (float)ring[(start + (uint32_t)i) & RING_MASK];
  }
  mean /= (float)n;

  float s0 = 0.0f;
  float s1 = 0.0f;
  float s2 = 0.0f;
  for (size_t i = 0; i < n; i++) {
    const float x = (float)ring[(start + (uint32_t)i) & RING_MASK] - mean;
    s0 = x + coeff * s1 - s2;
    s2 = s1;
    s1 = s0;
  }
  const float power = s1 * s1 + s2 * s2 - coeff * s1 * s2;
  return (power > 0.0f) ? (2.0f * sqrtf(power) / (float)n) : 0.0f;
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

  Serial.printf("ADC continuous OK: GPIO %u (ADC1 CH%u), %u Hz, read %u samples\n",
                detectorPin, (unsigned)adcChannel, SAMPLE_RATE,
                (unsigned)READ_SAMPLES);
  return true;
}

// Read one DMA frame (READ_SAMPLES) and append it to the ring buffer.
static bool readSamplesIntoRing() {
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

  for (size_t i = 0; i < READ_SAMPLES; i++) {
    const adc_digi_output_data_t *pkg =
        reinterpret_cast<const adc_digi_output_data_t *>(&dmaRaw[i * BYTES_PER_CONV]);
    uint16_t raw = pkg->type2.data;
    raw &= 0x0FFF;  // 12-bit

    ring[totalSamples & RING_MASK] = raw;
    totalSamples++;

    if (raw <= ADC_NEAR_ZERO) {
      nearZeroCount++;
    }
    if (raw >= ADC_NEAR_FULL) {
      nearFullCount++;
    }
  }
  return true;
}

// ---------------------------------------------------------------------------
// Frame processing
// ---------------------------------------------------------------------------

static void processFrame() {
  float amp[NUM_SLOTS];
  for (int s = 0; s < NUM_SLOTS; s++) {
    const uint32_t start = frameStart + SYNC_SAMPLES + GAP_SAMPLES +
                           (uint32_t)s * STRIDE_SAMPLES + WIN_OFFSET_SAMPLES;
    amp[s] = ringGoertzelAmp(start, WIN_N, coeffData64);
  }

  const float floorAmp = amp[NUM_LEDS];  // dark slot
  lastFloor = floorAmp;

  for (int k = 0; k < NUM_LEDS; k++) {
    float v = amp[k] - floorAmp;
    if (v < 0.0f) {
      v = 0.0f;
    }
    if (!haveFiltered) {
      filteredAmplitude[k] = v;
    } else {
      filteredAmplitude[k] += FILTER_ALPHA * (v - filteredAmplitude[k]);
    }
  }
  haveFiltered = true;
  framesProcessed++;

  if (!csvHeaderPrinted) {
    Serial.println(F("millis,F1,F2,F3,F4,F5,F6"));
    csvHeaderPrinted = true;
  }
  Serial.printf("%lu,%.3f,%.3f,%.3f,%.3f,%.3f,%.3f\n", (unsigned long)millis(),
                filteredAmplitude[0], filteredAmplitude[1],
                filteredAmplitude[2], filteredAmplitude[3],
                filteredAmplitude[4], filteredAmplitude[5]);
}

// One 32-sample block (1 ms): sync detection and frame completion.
static void processCoarseBlock(uint32_t b) {
  const uint32_t blockStart = b * (uint32_t)COARSE_N;
  const uint32_t blockEnd = blockStart + (uint32_t)COARSE_N;

  // Finish a pending frame first (its samples are all in the ring by now).
  if (framePending &&
      (int32_t)(blockEnd - (frameStart + FRAME_READY_SAMPLES)) >= 0) {
    processFrame();
    framePending = false;
  }

  const float a3 = ringGoertzelAmp(blockStart, COARSE_N, coeffSync32);
  const float a4 = ringGoertzelAmp(blockStart, COARSE_N, coeffData32);
  const bool syncLike = (a3 >= SYNC_MIN_AMP) && (a3 > SYNC_DOMINANCE * a4);

  if (syncLike) {
    if (runLen == 0) {
      runStartBlock = b;
      runPeak = 0.0f;
    }
    runLen++;
    runLastBlock = b;
    if (a3 > runPeak) {
      runPeak = a3;
    }
    return;
  }

  if (runLen == 0) {
    return;
  }

  // Run just ended on this (non-sync) block.
  const uint32_t len = runLen;
  runLen = 0;
  if (len < SYNC_MIN_BLOCKS || len > SYNC_MAX_BLOCKS) {
    return;
  }

  const uint32_t runStartSample = runStartBlock * (uint32_t)COARSE_N;
  const uint32_t runEndSample = (runLastBlock + 1) * (uint32_t)COARSE_N;
  const uint32_t center = (runStartSample + runEndSample) / 2;
  frameStart = center - SYNC_SAMPLES / 2;
  framePending = true;
  lastSyncAmp = runPeak;
  lastSyncMs = millis();
}

static void processNewBlocks() {
  while ((nextBlock + 1) * (uint32_t)COARSE_N <= totalSamples) {
    processCoarseBlock(nextBlock);
    nextBlock++;
  }
}

static void printDiag() {
  const uint32_t now = millis();
  if (now - lastDiagMs < DIAG_INTERVAL_MS) {
    return;
  }
  lastDiagMs = now;

  const bool noSync = (lastSyncMs == 0) || (now - lastSyncMs > NOSYNC_WARN_MS);
  Serial.printf(
      "#diag frames=%lu sync=%s syncAmp=%.1f floor=%.2f ovf=%lu incomplete=%lu "
      "near0=%lu nearFS=%lu\n",
      (unsigned long)framesProcessed, noSync ? "LOST" : "ok", lastSyncAmp,
      lastFloor, (unsigned long)dmaOverflowCount,
      (unsigned long)incompleteFrameCount, (unsigned long)nearZeroCount,
      (unsigned long)nearFullCount);
}

// ---------------------------------------------------------------------------

void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println();
  Serial.println(F("IR detector v2 (TDMA)"));
  Serial.println(F("SYNC 3 kHz 6 ms | LED slots 4 kHz 4 ms | dark slot | ~24 Hz"));

  coeffSync32 = goertzelCoeff(SYNC_BIN, COARSE_N);
  coeffData32 = goertzelCoeff(DATA_BIN_COARSE, COARSE_N);
  coeffData64 = goertzelCoeff(DATA_BIN_WIN, WIN_N);

  for (int i = 0; i < NUM_LEDS; i++) {
    filteredAmplitude[i] = 0.0f;
  }

  if (!initContinuousAdc()) {
    Serial.println(F("ADC init failed — halt."));
    while (true) {
      delay(1000);
    }
  }

  Serial.println(F("CSV: millis,F1..F6 (one row per frame). #diag lines every 2 s."));
}

void loop() {
  if (!readSamplesIntoRing()) {
    printDiag();
    return;
  }
  processNewBlocks();
  printDiag();
}
