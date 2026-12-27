// Step 3: wake, fetch one image, draw it, deep sleep until the timer or the button.
#include <Arduino.h>
#include <HTTPClient.h>
#include <WiFi.h>
#include <bb_epaper.h>
#include <esp_sleep.h>

#include "secrets.h"

#define PANEL EP75_800x480  // tested on this device

constexpr int PIN_SCK = 7, PIN_MOSI = 8, PIN_CS = 6, PIN_DC = 5, PIN_RST = 10, PIN_BUSY = 4;
constexpr int PIN_BUTTON = 2, PIN_BATTERY = 3;  // button is active low
constexpr int IMAGE_BYTES = 800 * 480 / 8;
constexpr uint32_t WIFI_TIMEOUT_MS = 15000;
constexpr uint32_t DEFAULT_SLEEP_S = 900, MIN_SLEEP_S = 60, MAX_SLEEP_S = 86400;

BBEPAPER epd(PANEL);
// -1 means "this stage did not run"
int wifiOk = -1, httpCode = -1, received = -1, rcWrite = -1, rcRefresh = -1;
uint32_t sleepSeconds = DEFAULT_SLEEP_S;

static float readBattery() {
  uint32_t millivolts = 0;
  for (int i = 0; i < 8; i++) millivolts += analogReadMilliVolts(PIN_BATTERY);
  return millivolts / 8 * 2 / 1000.0f;  // the board halves the voltage
}

static bool fetchImage(uint8_t *buffer, float battery, const char *wake) {
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  uint32_t start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < WIFI_TIMEOUT_MS) delay(100);
  wifiOk = WiFi.status() == WL_CONNECTED;
  if (!wifiOk) return false;

  HTTPClient http;
  if (!http.begin(IMAGE_URL)) return false;
  http.addHeader("X-Battery", String(battery, 2));
  http.addHeader("X-Wake", wake);
  const char *wanted[] = {"X-Sleep-Seconds"};
  http.collectHeaders(wanted, 1);
  httpCode = http.GET();
  if (httpCode == HTTP_CODE_OK) {
    long seconds = http.header("X-Sleep-Seconds").toInt();  // 0 if missing or not a number
    if (seconds > 0) sleepSeconds = constrain(seconds, (long)MIN_SLEEP_S, (long)MAX_SLEEP_S);
    if (http.getSize() == IMAGE_BYTES) received = http.getStreamPtr()->readBytes(buffer, IMAGE_BYTES);
  }
  http.end();
  return received == IMAGE_BYTES;
}

// On any failure this returns early and the panel keeps the current image
static void update(float battery, const char *wake) {
  // The constructor alone leaves refresh() and writePlane() disabled
  epd.setPanelType(PANEL);
  if (epd.allocBuffer(false) != BBEP_SUCCESS) return;

  bool ok = fetchImage((uint8_t *)epd.getBuffer(), battery, wake);
  WiFi.disconnect(true);
  WiFi.mode(WIFI_OFF);
  if (!ok) return;

  epd.initIO(PIN_DC, PIN_RST, PIN_BUSY, PIN_CS, PIN_MOSI, PIN_SCK);
  rcWrite = epd.writePlane();
  rcRefresh = epd.refresh(REFRESH_FULL);
  epd.sleep(DEEP_SLEEP);
}

static void deepSleep() {
  // Wake is level triggered: a button that is still held would wake the chip at once
  pinMode(PIN_BUTTON, INPUT_PULLUP);
  uint32_t start = millis();
  while (digitalRead(PIN_BUTTON) == LOW && millis() - start < 5000) delay(20);
  if (digitalRead(PIN_BUTTON) == HIGH) {
    esp_err_t rc = esp_deep_sleep_enable_gpio_wakeup(1ULL << PIN_BUTTON, ESP_GPIO_WAKEUP_GPIO_LOW);
    if (rc != ESP_OK) Serial.printf("button wake failed: %d\n", rc);
  }
  esp_sleep_enable_timer_wakeup((uint64_t)sleepSeconds * 1000000ULL);
  Serial.flush();
  esp_deep_sleep_start();
}

void setup() {
  // Read first: the display library uses light sleep, which changes the cause
  esp_sleep_wakeup_cause_t cause = esp_sleep_get_wakeup_cause();
  const char *wake = cause == ESP_SLEEP_WAKEUP_TIMER  ? "timer"
                     : cause == ESP_SLEEP_WAKEUP_GPIO ? "button"
                                                      : "power";
  Serial.begin(115200);
  delay(3000);  // time to start an upload or open the monitor

  float battery = readBattery();  // before Wi-Fi pulls the voltage down
  update(battery, wake);
  Serial.printf("wake=%s battery=%.2f wifi=%d http=%d bytes=%d write=%d refresh=%d sleep=%lu s\n", wake, battery,
                wifiOk, httpCode, received, rcWrite, rcRefresh, (unsigned long)sleepSeconds);
  deepSleep();
}

void loop() {}  // never reached
