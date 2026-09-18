/* AS7341_Sensitivity — stream all spectral channels with LED ring ON.
 *
 * 60-LED WS2812B ring on GPIO 12: three 20-LED sectors — red, green, blue.
 * Serial (115200): newline CSV of F1,F2,F3,F4,F5,F6,F7,F8,Clear,NIR (no header).
 * Baseline / AbsDeltaSum / RGB normalization are handled in the Python GUI.
 */

#include <Adafruit_AS7341.h>
#include <Adafruit_NeoPixel.h>
#include <HublinkNodeRaven.h>

raven::HublinkNode node;
Adafruit_AS7341 as7341;

static constexpr uint8_t kNeoPixelPin = raven::PIN_GPIO12;
static constexpr uint8_t kNeoPixelCount = 60;
static constexpr uint8_t kSectorLen = 20; // 60 / 3
Adafruit_NeoPixel pixels(kNeoPixelCount, kNeoPixelPin, NEO_GRB + NEO_KHZ800);

static void setIlluminationLeds() {
  // 50% brightness to keep AS7341 channels off the rail (esp. green).
  static constexpr uint8_t kBright = 128; // 255 / 2
  // 0–19 red, 20–39 green, 40–59 blue
  for (uint8_t i = 0; i < kSectorLen; ++i) {
    pixels.setPixelColor(i, pixels.Color(kBright, 0, 0));
  }
  for (uint8_t i = kSectorLen; i < 2 * kSectorLen; ++i) {
    pixels.setPixelColor(i, pixels.Color(0, kBright, 0));
  }
  for (uint8_t i = 2 * kSectorLen; i < kNeoPixelCount; ++i) {
    pixels.setPixelColor(i, pixels.Color(0, 0, kBright));
  }
  pixels.show();
}

static void printChannels(const uint16_t readings[12]) {
  // Adafruit indices 0..9: F1–F8, Clear, NIR
  for (uint8_t i = 0; i < 10; ++i) {
    if (i > 0) {
      Serial.print(',');
    }
    Serial.print(readings[i]);
  }
  Serial.println();
}

void setup() {
  Serial.begin(115200);
  while (!Serial) {
    delay(1);
  }
  delay(200);
  Serial.println();
  Serial.println(F("=== AS7341_Sensitivity ==="));
  Serial.println(F("--- INIT ---"));

  node.beginHardware();
  node.beginI2C();
  delay(50);

  pixels.begin();
  pixels.clear();
  pixels.show();

  if (!as7341.begin()) {
    Serial.println(F("INIT: AS7341 not found"));
    while (1) {
      delay(10);
    }
  }

  as7341.setATIME(100);
  as7341.setASTEP(100);
  as7341.setGain(AS7341_GAIN_64X);
  Serial.println(F("INIT: OK"));

  setIlluminationLeds();
  delay(50);

  Serial.println(F("Streaming F1..NIR CSV"));
}

void loop() {
  uint16_t readings[12];
  if (!as7341.readAllChannels(readings)) {
    Serial.println(F("LIVE: read error"));
    return;
  }
  printChannels(readings);
}
