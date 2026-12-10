/*
  ANCHOR IR receiver v1.0 — bench test
  Board: TLV9062 TIA + AC gain stage, MCP4017T-104 rheostat (U2)

  What the Arduino has to control
  --------------------------------
  X5 (JST SH, SM04B-SRSS-TB), pin 1 marked on the connector:
    1  GND    Arduino GND
    2  +3V3   Arduino 3.3 V pin. This powers the op-amp and the pot.
    3  SDA    I2C data
    4  SCL    I2C clock

  There is no enable pin and no analog pin on X5. Do not feed +3V3 from a
  GPIO or from the 5 V pin. A 5 V Arduino's I2C high is above the pot's
  VDD+0.3 V limit, so use a 3.3 V board (Nano 33, ESP32, Feather, ...).

  TP6 is the only analog output (/ADC). Wire it to PIN_ADC below if you
  want the sweep to log amplitude. A scope on TP6 is the better measurement;
  the ADC log is for comparing wiper codes.

  The bus has no pull-ups on this board. Internal pull-ups usually work for
  a short lead at 100 kHz. If address 0x2F does not ACK, add 4.7 k from
  SDA and from SCL to the board's 3.3 V (not to 5 V).

  What the pot actually does
  --------------------------
  U2 is the feedback resistor of the second stage (non-inverting).
  R5 (1 k) + C29 (1 uF) is the ground leg, so the stage is unity gain at
  DC and reaches full gain above ~160 Hz.

    Rwb(code) = 100 k * code / 127 + Rw     Rw ~ 100 ohm, code 0..127
    Gain      = 1 + Rwb / 1 k               flat from ~200 Hz to ~7 kHz
    Zt        = 100 k * Gain                TIA (R10) times that gain

  MCP4017T-104, I2C address 0x2F, volatile. Every power-up loads code 63
  (0x3F, gain ~51) until this sketch writes something else. RAB is ±20%,
  so treat the printed gain as a guide and pick the code from TP6 amplitude.

  TP6 does not show steady light. Ambient IR only moves the TIA output
  (U1 pin 1, no test point). TP6 sits at VREF (~1.34 V) and shows the
  modulated part. Quiescent headroom is about 1.3 V down and 1.9 V up
  before the 3.3 V rail. If TP6 is already stuck near 0 V or 3.3 V with
  the source off, the TIA is railed and no wiper code will fix it.

  Suggested codes  (nominal, Rw = 100 ohm)
  -----------------------------------------
    code   Rwb      gain    Zt       modulated Iph for 0.5 V at TP6
     8     6.4 k    7.4     0.74 M   0.68 uA     close, bright LED
    16    12.7 k   13.7     1.37 M   0.37 uA     close LED, start here if clipping
    32    25.3 k   26.3     2.63 M   0.19 uA     recommended first set
    48    37.9 k   38.9     3.89 M   0.13 uA
    63    49.7 k   50.7     5.07 M   0.10 uA     power-on value, easy to clip
    96    75.7 k   76.7     7.67 M   0.07 uA     weak / far source
   127   100.1 k  101      10.1 M    0.05 uA     more noise than signal, usually

  Start at 32. If the pulse at TP6 is under ~100 mV, try 48 then 63 then 96.
  If it clips (flat top near 3.3 V or flat bottom near 0 V), try 16 then 8.
  Codes 0-4 only tell you the TIA itself is too hot; the pot is not the limit.
  Usable band at TP6 is about 200 Hz to 7 kHz (C29/R5 high-pass, R6/C3 low-pass).
  Modulate the IR. A DC LED will not move TP6.

  Serial 115200. Type "help".
*/

#include <Wire.h>
#include "adc_sample.h"

// ---- edit these ----------------------------------------------------------
const uint8_t MCP4017_ADDR = 0x2F;
const uint32_t I2C_HZ = 100000;

// -1 uses the board's default I2C pins (Uno/Nano A4/A5, ESP32 21/22).
const int PIN_SDA = -1;
const int PIN_SCL = -1;

// TP6 -> this pin. -1 turns analog logging off until you send "adc A0".
int adcPin = -1;
uint8_t adcBits = 10;          // 10 on AVR, 12 on Nano 33 / ESP32
float adcVref = 3.3f;          // must match the board analog reference

const uint8_t DEFAULT_CODE = 32;   // gain ~26. Change this, or send "set N".
const uint16_t SETTLE_MS = 50;     // analog settle after a wiper write
uint16_t sampleMs = 200;           // ADC window for read / sweep

// Schematic values used only to print gain. They do not program the board.
const float RAB_OHM = 100000.0f;
const float RW_OHM = 100.0f;
const float R5_OHM = 1000.0f;
const float R10_OHM = 100000.0f;
const float R1_OHM = 100000.0f;
const float R2_OHM = 68000.0f;
const float VDD = 3.3f;
// --------------------------------------------------------------------------

const uint8_t CODE_MAX = 127;

uint8_t currentCode = DEFAULT_CODE;
bool potOk = false;
uint8_t stepSize = 1;

float wiperOhms(uint8_t code) {
  return (RAB_OHM * code) / CODE_MAX + RW_OHM;
}

float stageGain(uint8_t code) {
  return 1.0f + wiperOhms(code) / R5_OHM;
}

float vrefVolts() {
  return VDD * R2_OHM / (R1_OHM + R2_OHM);
}

bool mcpWrite(uint8_t code) {
  Wire.beginTransmission(MCP4017_ADDR);
  Wire.write(code & CODE_MAX);          // bit 7 is don't-care
  return Wire.endTransmission() == 0;
}

bool mcpRead(uint8_t &code) {
  if (Wire.requestFrom((int)MCP4017_ADDR, 1) != 1) {
    return false;
  }
  code = Wire.read() & CODE_MAX;
  return true;
}

bool applyCode(uint8_t code) {
  code &= CODE_MAX;
  if (!mcpWrite(code)) {
    potOk = false;
    Serial.println(F("write failed (no ACK). Check 3.3 V, GND, SDA, SCL, pull-ups."));
    return false;
  }
  delay(2);
  uint8_t got = 0xFF;
  if (!mcpRead(got)) {
    potOk = false;
    Serial.println(F("read-back failed."));
    return false;
  }
  potOk = true;
  currentCode = got;
  if (got != code) {
    Serial.print(F("read-back mismatch, device has "));
    Serial.println(got);
  }
  return true;
}

float countsToVolts(int counts) {
  float fullScale = (float)((1UL << adcBits) - 1);
  return counts * adcVref / fullScale;
}

Sample sampleAdc(uint16_t ms) {
  Sample s;
  s.valid = false;
  s.vdc = 0;
  s.vmin = 0;
  s.vmax = 0;
  if (adcPin < 0) {
    return s;
  }
  uint32_t t0 = millis();
  uint32_t n = 0;
  uint32_t sum = 0;
  int vmin = 32767;
  int vmax = 0;
  while ((uint32_t)(millis() - t0) < ms) {
    int v = analogRead(adcPin);
    sum += (uint32_t)v;
    if (v < vmin) vmin = v;
    if (v > vmax) vmax = v;
    n++;
    if (Serial.available()) {
      break;   // a new command aborts a long sample
    }
  }
  if (n == 0) {
    return s;
  }
  s.valid = true;
  s.vdc = countsToVolts((int)(sum / n));
  s.vmin = countsToVolts(vmin);
  s.vmax = countsToVolts(vmax);
  return s;
}

void printAnalog(const Sample &s) {
  if (!s.valid) {
    Serial.println(F("  adc off (send \"adc A0\" after wiring TP6)"));
    return;
  }
  float vpp = s.vmax - s.vmin;
  Serial.print(F("  Vdc "));
  Serial.print(s.vdc, 3);
  Serial.print(F("   Vmin "));
  Serial.print(s.vmin, 3);
  Serial.print(F("   Vmax "));
  Serial.print(s.vmax, 3);
  Serial.print(F("   Vpp "));
  Serial.print(vpp, 3);
  bool clipped = (s.vmin < 0.15f) || (s.vmax > (adcVref - 0.15f));
  if (clipped) {
    Serial.print(F("   CLIP — lower the code"));
  } else if (vpp < 0.05f && fabsf(s.vdc - vrefVolts()) > 0.25f) {
    Serial.print(F("   DC not at VREF — TP6 unwired, or TIA railed"));
  } else if (vpp < 0.10f) {
    Serial.print(F("   small — try a higher code"));
  } else if (vpp > 1.50f) {
    Serial.print(F("   large — 48/32/16 if this clips on a real pulse"));
  }
  Serial.println();
}

void printCode(uint8_t code, bool withSample) {
  float ohm = wiperOhms(code);
  float gain = stageGain(code);
  float ztMeg = (R10_OHM * gain) / 1.0e6f;
  Serial.print(F("code "));
  Serial.print(code);
  Serial.print(F("   Rwb "));
  Serial.print(ohm, 0);
  Serial.print(F(" ohm   gain "));
  Serial.print(gain, 1);
  Serial.print(F("   Zt "));
  Serial.print(ztMeg, 2);
  Serial.println(F(" Mohm"));
  if (withSample && adcPin >= 0) {
    delay(SETTLE_MS);
    printAnalog(sampleAdc(sampleMs));
  }
}

void printHelp() {
  Serial.println(F("set <0-127>       write wiper"));
  Serial.println(F("set gain <n>      nearest code to that AC gain"));
  Serial.println(F("set ohm <n>       nearest code to that Rwb"));
  Serial.println(F("get               read wiper"));
  Serial.println(F("+  -              step by the current step size"));
  Serial.println(F("step <n>          step size for + / -"));
  Serial.println(F("sweep [a b step]  default 0 127 8, aborts if you type"));
  Serial.println(F("read              one ADC window on TP6"));
  Serial.println(F("watch             print ADC until you type"));
  Serial.println(F("window <ms>       ADC window"));
  Serial.println(F("preset low|start|por|high|max"));
  Serial.println(F("                  16, 32, 63, 96, 127"));
  Serial.println(F("table             print the suggested codes"));
  Serial.println(F("adc A0|off        TP6 analog pin"));
  Serial.println(F("scan              I2C addresses that ACK"));
  Serial.println(F("help"));
}

void printTable() {
  const uint8_t codes[] = {8, 16, 32, 48, 63, 96, 127};
  Serial.println(F("code   ohm     gain    Zt_Mohm   uA_for_0.5V"));
  for (uint8_t i = 0; i < sizeof(codes); i++) {
    uint8_t code = codes[i];
    float ohm = wiperOhms(code);
    float gain = stageGain(code);
    float zt = R10_OHM * gain;
    Serial.print(code);
    Serial.print('\t');
    Serial.print(ohm, 0);
    Serial.print('\t');
    Serial.print(gain, 1);
    Serial.print('\t');
    Serial.print(zt / 1.0e6f, 2);
    Serial.print('\t');
    Serial.println((0.5f / zt) * 1.0e6f, 3);
  }
  Serial.println(F("Start at 32. Up if Vpp < 0.1 V. Down if the pulse clips."));
}

uint8_t codeForGain(float gain) {
  if (gain < 1.0f) gain = 1.0f;
  float rw = (gain - 1.0f) * R5_OHM - RW_OHM;
  int code = (int)(rw * CODE_MAX / RAB_OHM + 0.5f);
  if (code < 0) code = 0;
  if (code > CODE_MAX) code = CODE_MAX;
  return (uint8_t)code;
}

uint8_t codeForOhms(float ohm) {
  float rw = ohm - RW_OHM;
  int code = (int)(rw * CODE_MAX / RAB_OHM + 0.5f);
  if (code < 0) code = 0;
  if (code > CODE_MAX) code = CODE_MAX;
  return (uint8_t)code;
}

void scanBus() {
  uint8_t found = 0;
  for (uint8_t addr = 1; addr < 127; addr++) {
    Wire.beginTransmission(addr);
    if (Wire.endTransmission() == 0) {
      Serial.print(F("ACK 0x"));
      if (addr < 16) Serial.print('0');
      Serial.println(addr, HEX);
      found++;
    }
  }
  if (found == 0) {
    Serial.println(F("no devices. Power, wiring, or pull-ups."));
  }
}

int parseAdcPin(const char *s) {
  if (strcmp(s, "off") == 0) return -1;
  if ((s[0] == 'A' || s[0] == 'a') && s[1] >= '0' && s[1] <= '9') {
    return A0 + atoi(s + 1);
  }
  return atoi(s);
}

void applyAdcResolution() {
#if defined(ARDUINO_ARCH_ESP32) || defined(ARDUINO_ARCH_SAMD) || \
    defined(ARDUINO_ARCH_MBED) || defined(ARDUINO_ARCH_RP2040)
  analogReadResolution(adcBits);
#else
  adcBits = 10;   // AVR analogRead is 10-bit
#endif
}

bool sweepAborted() {
  if (!Serial.available()) return false;
  while (Serial.available()) Serial.read();
  Serial.println(F("sweep stopped"));
  return true;
}

void runSweep(uint8_t startCode, uint8_t endCode, uint8_t stride) {
  if (stride == 0) stride = 1;
  Serial.println(F("code,ohm,gain,zt_Mohm,vdc,vmin,vmax,vpp"));
  int step = (endCode >= startCode) ? (int)stride : -(int)stride;
  int code = startCode;
  for (;;) {
    if (!applyCode((uint8_t)code)) return;
    delay(SETTLE_MS);
    Sample s = sampleAdc(adcPin >= 0 ? sampleMs : 0);
    Serial.print(currentCode);
    Serial.print(',');
    Serial.print(wiperOhms(currentCode), 0);
    Serial.print(',');
    Serial.print(stageGain(currentCode), 2);
    Serial.print(',');
    Serial.print((R10_OHM * stageGain(currentCode)) / 1.0e6f, 3);
    Serial.print(',');
    if (s.valid) {
      Serial.print(s.vdc, 3);
      Serial.print(',');
      Serial.print(s.vmin, 3);
      Serial.print(',');
      Serial.print(s.vmax, 3);
      Serial.print(',');
      Serial.println(s.vmax - s.vmin, 3);
    } else {
      Serial.println(F(",,,"));
    }
    if (code == (int)endCode) return;
    int next = code + step;
    if ((step > 0 && next >= (int)endCode) || (step < 0 && next <= (int)endCode)) {
      code = endCode;   // always include the last code
    } else {
      code = next;
    }
    if (sweepAborted()) return;
  }
}

void handleLine(char *line) {
  char *cmd = strtok(line, " \t");
  if (cmd == nullptr || cmd[0] == '\0') return;

  if (strcmp(cmd, "help") == 0 || strcmp(cmd, "?") == 0) {
    printHelp();
    return;
  }
  if (strcmp(cmd, "table") == 0) {
    printTable();
    return;
  }
  if (strcmp(cmd, "get") == 0) {
    uint8_t got = 0;
    if (!mcpRead(got)) {
      Serial.println(F("read failed"));
      return;
    }
    currentCode = got;
    printCode(got, false);
    return;
  }
  if (strcmp(cmd, "set") == 0) {
    char *arg = strtok(nullptr, " \t");
    if (arg == nullptr) {
      Serial.println(F("set <0-127> | set gain <n> | set ohm <n>"));
      return;
    }
    uint8_t code;
    if (strcmp(arg, "gain") == 0) {
      char *v = strtok(nullptr, " \t");
      if (v == nullptr) {
        Serial.println(F("set gain <n>"));
        return;
      }
      code = codeForGain(atof(v));
    } else if (strcmp(arg, "ohm") == 0 || strcmp(arg, "ohms") == 0) {
      char *v = strtok(nullptr, " \t");
      if (v == nullptr) {
        Serial.println(F("set ohm <n>"));
        return;
      }
      code = codeForOhms(atof(v));
    } else {
      int n = atoi(arg);
      if (n < 0 || n > CODE_MAX) {
        Serial.println(F("code is 0..127"));
        return;
      }
      code = (uint8_t)n;
    }
    if (applyCode(code)) printCode(currentCode, true);
    return;
  }
  if (strcmp(cmd, "+") == 0 || strcmp(cmd, "up") == 0) {
    int n = (int)currentCode + stepSize;
    if (n > CODE_MAX) n = CODE_MAX;
    if (applyCode((uint8_t)n)) printCode(currentCode, true);
    return;
  }
  if (strcmp(cmd, "-") == 0 || strcmp(cmd, "down") == 0) {
    int n = (int)currentCode - stepSize;
    if (n < 0) n = 0;
    if (applyCode((uint8_t)n)) printCode(currentCode, true);
    return;
  }
  if (strcmp(cmd, "step") == 0) {
    char *v = strtok(nullptr, " \t");
    if (v == nullptr) {
      Serial.println(stepSize);
      return;
    }
    int n = atoi(v);
    if (n < 1) n = 1;
    if (n > CODE_MAX) n = CODE_MAX;
    stepSize = (uint8_t)n;
    Serial.print(F("step "));
    Serial.println(stepSize);
    return;
  }
  if (strcmp(cmd, "sweep") == 0) {
    int a = 0, b = CODE_MAX, st = 8;
    char *p = strtok(nullptr, " \t");
    if (p) a = atoi(p);
    p = strtok(nullptr, " \t");
    if (p) b = atoi(p);
    p = strtok(nullptr, " \t");
    if (p) st = atoi(p);
    if (a < 0) a = 0;
    if (b < 0) b = 0;
    if (a > CODE_MAX) a = CODE_MAX;
    if (b > CODE_MAX) b = CODE_MAX;
    if (st < 1) st = 1;
    runSweep((uint8_t)a, (uint8_t)b, (uint8_t)st);
    return;
  }
  if (strcmp(cmd, "read") == 0) {
    printAnalog(sampleAdc(sampleMs));
    return;
  }
  if (strcmp(cmd, "watch") == 0) {
    Serial.println(F("watching TP6, type anything to stop"));
    while (!Serial.available()) {
      printAnalog(sampleAdc(sampleMs));
    }
    while (Serial.available()) Serial.read();
    return;
  }
  if (strcmp(cmd, "window") == 0) {
    char *v = strtok(nullptr, " \t");
    if (v == nullptr) {
      Serial.println(sampleMs);
      return;
    }
    int n = atoi(v);
    if (n < 10) n = 10;
    if (n > 5000) n = 5000;
    sampleMs = (uint16_t)n;
    Serial.print(F("window "));
    Serial.println(sampleMs);
    return;
  }
  if (strcmp(cmd, "preset") == 0) {
    char *name = strtok(nullptr, " \t");
    if (name == nullptr) {
      Serial.println(F("low=16 start=32 por=63 high=96 max=127"));
      return;
    }
    uint8_t code = DEFAULT_CODE;
    if (strcmp(name, "low") == 0) code = 16;
    else if (strcmp(name, "start") == 0) code = 32;
    else if (strcmp(name, "por") == 0) code = 0x3F;
    else if (strcmp(name, "high") == 0) code = 96;
    else if (strcmp(name, "max") == 0) code = 127;
    else {
      Serial.println(F("low, start, por, high, max"));
      return;
    }
    if (applyCode(code)) printCode(currentCode, true);
    return;
  }
  if (strcmp(cmd, "adc") == 0) {
    char *p = strtok(nullptr, " \t");
    if (p == nullptr) {
      Serial.println(adcPin);
      return;
    }
    adcPin = parseAdcPin(p);
    if (adcPin >= 0) pinMode(adcPin, INPUT);
    Serial.print(F("adc pin "));
    Serial.println(adcPin);
    return;
  }
  if (strcmp(cmd, "scan") == 0) {
    scanBus();
    return;
  }
  Serial.println(F("unknown command, type help"));
}

void setup() {
  Serial.begin(115200);
  uint32_t t0 = millis();
  while (!Serial && (millis() - t0) < 2000) {
    // Native-USB boards (Nano 33) need a moment to enumerate.
  }

  Serial.println();
  Serial.println(F("ANCHOR IR receiver test"));
  Serial.println(F("X5: 1=GND  2=+3V3  3=SDA  4=SCL"));
  Serial.print(F("VREF ~ "));
  Serial.print(vrefVolts(), 2);
  Serial.println(F(" V at TP6 with no modulation"));
  Serial.println(F("Recommended wiper: 32 (gain ~26). POR default is 63."));
  Serial.println(F("Type help. Type table for the code list."));

#if defined(ARDUINO_ARCH_ESP32)
  if (PIN_SDA >= 0 && PIN_SCL >= 0) Wire.begin(PIN_SDA, PIN_SCL);
  else Wire.begin();
#elif defined(ARDUINO_ARCH_SAMD) || defined(ARDUINO_ARCH_MBED)
  if (PIN_SDA >= 0 && PIN_SCL >= 0) Wire.begin(PIN_SDA, PIN_SCL);
  else Wire.begin();
#else
  Wire.begin();   // AVR default: SDA=A4, SCL=A5. Ignore PIN_SDA / PIN_SCL.
#endif
  Wire.setClock(I2C_HZ);
  applyAdcResolution();
  if (adcPin >= 0) pinMode(adcPin, INPUT);

  delay(10);   // pot POR is already done if 3.3 V came up with the Arduino
  if (applyCode(DEFAULT_CODE)) {
    Serial.println(F("MCP4017 ACK at 0x2F"));
    printCode(currentCode, false);
  } else {
    Serial.println(F("MCP4017 not found. Send scan after checking wiring."));
  }
}

void loop() {
  static char buf[64];
  static uint8_t len = 0;

  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      buf[len] = '\0';
      handleLine(buf);
      len = 0;
      continue;
    }
    if (len < sizeof(buf) - 1) {
      buf[len++] = c;
    }
  }
}
