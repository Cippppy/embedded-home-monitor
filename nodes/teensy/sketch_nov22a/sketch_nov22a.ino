/*
 * teensy_node.ino  --  Sensor Node A (Teensy 4.1)
 * Home Monitoring System, EN.525.743 Fall 2026 -- Christian Cipolletta
 *
 *   IR / PIR motion sensor  -> digital pin 2 (interrupt on CHANGE)
 *   ESP-01 (AT firmware)    -> Serial1 (pin 0 = RX1, pin 1 = TX1), 115200 baud
 *   Optional microphone     -> A0 (pin 14), sampled at 1 kHz by an IntervalTimer
 *
 * The ESP joins the home Wi-Fi and holds one TCP connection to the Raspberry Pi.
 * The Teensy sends one JSON object per line ("JSON lines"):
 *
 *   {"node":"teensy41","token":"...","type":"hello","fw":"1.0"}
 *   {"node":"teensy41","token":"...","type":"motion","seq":7,"state":1,"age_ms":12}
 *   {"node":"teensy41","token":"...","type":"status","seq":8,"motion":0,...}
 *
 * Motion edges are sent immediately (queued while offline, age_ms lets the Pi
 * back-date them). A status line goes out every STATUS_INTERVAL_MS and doubles
 * as a heartbeat. If Wi-Fi or TCP drops, the sketch reconnects on its own and
 * escalates to a full ESP reset if that keeps failing.
 *
 * Bring-up tip: set PASSTHROUGH_MODE to 1 to talk to the ESP directly from the
 * Arduino Serial Monitor (115200, "Both NL & CR") and type AT commands by hand.
 */

#include <Arduino.h>
#include <IntervalTimer.h>
#include <stdarg.h>

// Defined up here because the Arduino IDE inserts function prototypes near the
// top of the sketch, and espWaitFor()'s prototype needs this type to exist.
enum WaitResult { W_OK, W_FAIL, W_TIMEOUT };

// ============================ USER CONFIG ==================================
const char*    WIFI_SSID  = "Pike Alum (#NeverStopPiking)";
const char*    WIFI_PASS  = "FullSend123";
const char*    PI_HOST    = "10.0.0.52";   // Pi's reserved (DHCP) LAN address
const uint16_t PI_PORT    = 5005;             // must match pi_teensy_receiver.py
const char*    NODE_ID    = "teensy41";
const char*    NODE_TOKEN = "change-me";      // must match TEENSY_TOKEN on the Pi

#define ESP_SERIAL Serial1                    // pin 0 = RX1, pin 1 = TX1
const uint32_t ESP_BAUD    = 115200;          // first baud to try; newer AT firmware: 115200, old Ai-Thinker 0.9.x: often 9600
// If the ESP doesn't answer, the sketch tries these in turn and reports the one that works
const uint32_t ESP_BAUDS[] = { 115200, 9600, 57600, 74880, 38400, 19200 };
const int      ESP_RST_PIN = 3;               // Teensy pin wired to ESP RST, or -1 if not wired

// IR / motion module
const int      IR_PIN          = 2;
const bool     IR_ACTIVE_HIGH  = true;   // PIR (HC-SR501, AM312): true.  IR obstacle (FC-51 etc.): false
const uint32_t IR_DEBOUNCE_MS  = 50;
const uint32_t IR_WARMUP_MS    = 30000;  // PIRs need ~30-60 s to settle after power-up. Obstacle sensor: 0

// Microphone (CDR: analog mic on this node). Set to 1 once the mic is wired.
#define USE_MIC 0
const int      MIC_PIN = A0;              // pin 14
const uint32_t MIC_SAMPLE_US = 1000;      // 1 kHz

const uint32_t STATUS_INTERVAL_MS = 2000; // heartbeat / sensor status period

#define PASSTHROUGH_MODE 0   // 1 = USB Serial <-> ESP bridge for manual AT testing
#define DEBUG_ESP        0   // 1 = print every line the ESP sends to the Serial Monitor
const char* FW_VERSION = "1.0";
// ==========================================================================

// Debug print to USB Serial; turns "\n" into "\r\n" so every terminal starts a new line
static void dbgPrintf(const char* fmt, ...) {
  char buf[256];
  va_list ap; va_start(ap, fmt); vsnprintf(buf, sizeof buf, fmt, ap); va_end(ap);
  for (const char* p = buf; *p; p++) { if (*p == '\n') Serial.write('\r'); Serial.write(*p); }
}
#define DBG(...) dbgPrintf(__VA_ARGS__)

// ---------------------------------------------------------------- state ---
static bool espReady = false;   // ESP answered AT and is configured
static bool wifiUp   = false;   // joined the access point
static bool tcpUp    = false;   // TCP link to the Pi is open

static uint32_t seqCounter   = 0;
static uint32_t motionCount  = 0;   // number of inactive->active transitions
static uint32_t droppedEvts  = 0;   // events lost because the offline queue overflowed

// ------------------------------------------------- IR edge capture (ISR) ---
struct Edge { uint32_t t; uint8_t level; };
static volatile Edge    edgeQ[16];
static volatile uint8_t eqHead = 0, eqTail = 0;

void irISR() {
  uint8_t next = (eqHead + 1) & 15;
  if (next != eqTail) {               // if full, drop; the pin reconciliation below recovers
    edgeQ[eqHead].t = millis();
    edgeQ[eqHead].level = digitalRead(IR_PIN);
    eqHead = next;
  }
}

// ----------------------------------------- outgoing motion-event queue ---
struct MotionEvt { uint32_t t; uint32_t seq; uint8_t state; };
static MotionEvt evQ[32];
static uint8_t   evHead = 0, evTail = 0;

static void queueMotion(bool active, uint32_t t) {
  uint8_t next = (evHead + 1) & 31;
  if (next == evTail) { evTail = (evTail + 1) & 31; droppedEvts++; }  // overwrite oldest
  evQ[evHead] = { t, ++seqCounter, (uint8_t)active };
  evHead = next;
  if (active) motionCount++;
  digitalWrite(LED_BUILTIN, active);
  DBG("[IR] motion %s (t=%lu ms)\n", active ? "ACTIVE" : "idle", (unsigned long)t);
}

static bool     irStable = false;
static uint32_t irLastChange = 0;
static bool     irArmed = false;

static inline bool levelIsActive(int level) { return IR_ACTIVE_HIGH ? (level == HIGH) : (level == LOW); }

static void processIr() {
  uint32_t now = millis();

  if (!irArmed) {                     // ignore output while a PIR warms up
    if (now < IR_WARMUP_MS) { eqTail = eqHead; return; }
    irArmed = true;
    irStable = levelIsActive(digitalRead(IR_PIN));
    irLastChange = now;
    eqTail = eqHead;
    DBG("[IR] armed, initial state %s\n", irStable ? "ACTIVE" : "idle");
    if (irStable) queueMotion(true, now);
    return;
  }

  while (eqTail != eqHead) {
    noInterrupts();
    Edge e = { edgeQ[eqTail].t, edgeQ[eqTail].level };
    eqTail = (eqTail + 1) & 15;
    interrupts();
    bool active = levelIsActive(e.level);
    if (active != irStable && (e.t - irLastChange) >= IR_DEBOUNCE_MS) {
      irStable = active; irLastChange = e.t; queueMotion(active, e.t);
    }
  }
  // Reconcile with the real pin level (covers bounces rejected above / overflow)
  bool pinActive = levelIsActive(digitalRead(IR_PIN));
  if (pinActive != irStable && (now - irLastChange) >= IR_DEBOUNCE_MS) {
    irStable = pinActive; irLastChange = now; queueMotion(pinActive, now);
  }
}

// ----------------------------------------------------------- microphone ---
#if USE_MIC
IntervalTimer micTimer;
static volatile uint16_t micMin = 4095, micMax = 0;
static volatile uint32_t micN = 0, micSum = 0;
static volatile uint64_t micSumSq = 0;

void micISR() {
  uint16_t v = analogRead(MIC_PIN);
  if (v < micMin) micMin = v;
  if (v > micMax) micMax = v;
  micSum += v; micSumSq += (uint32_t)v * v; micN++;
}

// Peak-to-peak and RMS (AC part, ADC counts 0-4095) since the last call
static void takeMicStats(int &pp, int &rms) {
  noInterrupts();
  uint16_t mn = micMin, mx = micMax; uint32_t n = micN, s = micSum; uint64_t sq = micSumSq;
  micMin = 4095; micMax = 0; micN = 0; micSum = 0; micSumSq = 0;
  interrupts();
  if (n == 0) { pp = 0; rms = 0; return; }
  double mean = (double)s / n;
  double var  = (double)sq / n - mean * mean;
  pp  = mx - mn;
  rms = var > 0 ? (int)(sqrt(var) + 0.5) : 0;
}
#endif

// ------------------------------------------------------ ESP AT plumbing ---
static char   win[256];  static size_t winLen  = 0;   // rolling window for reply matching
static char   line[256]; static size_t lineLen = 0;   // current line for async messages

static void handleEspLine(const char* l) {
#if DEBUG_ESP
  DBG("  ESP< %s\n", l);
#endif
  if (strcmp(l, "CLOSED") == 0 || strstr(l, ",CLOSED") || strcmp(l, "Unlink") == 0) {  // "Unlink" = old 0.9.x firmware
    if (tcpUp) DBG("[NET] TCP closed by peer\n");
    tcpUp = false;
  } else if (strstr(l, "WIFI DISCONNECT")) {
    if (wifiUp) DBG("[NET] Wi-Fi lost\n");
    wifiUp = false; tcpUp = false;
  } else if (strstr(l, "WIFI GOT IP")) {
    wifiUp = true;
  } else if (strcmp(l, "ready") == 0) {     // ESP rebooted (brown-out?) -> reconfigure
    espReady = false; wifiUp = false; tcpUp = false;
  }
}

static void espFeed(char c) {
  if (winLen >= sizeof(win) - 1) { memmove(win, win + 128, winLen - 128); winLen -= 128; }
  win[winLen++] = c; win[winLen] = 0;

  if (c == '\n') {
    if (lineLen && line[lineLen - 1] == '\r') lineLen--;
    line[lineLen] = 0;
    if (lineLen) handleEspLine(line);
    lineLen = 0;
  } else if (lineLen < sizeof(line) - 1) {
    line[lineLen++] = c;
  }
}

static void espPoll() { while (ESP_SERIAL.available()) espFeed((char)ESP_SERIAL.read()); }

// Wait for `expect` in the ESP output; "ERROR"/"FAIL" end the wait early.
// Sensors keep being serviced so a slow Wi-Fi join never hides motion.
static WaitResult espWaitFor(const char* expect, uint32_t timeoutMs) {
  uint32_t start = millis();
  while (millis() - start < timeoutMs) {
    while (ESP_SERIAL.available()) {
      espFeed((char)ESP_SERIAL.read());
      if (strstr(win, expect)) return W_OK;
      if (strstr(win, "ERROR") || strstr(win, "FAIL")) return W_FAIL;
    }
    processIr();
    yield();
  }
  return W_TIMEOUT;
}

static void espSendRaw(const char* cmd) {
  espPoll();                       // handle anything pending first
  winLen = 0; win[0] = 0;
  ESP_SERIAL.print(cmd);
  ESP_SERIAL.print("\r\n");
}

static bool espCmd(const char* cmd, const char* expect = "OK", uint32_t timeoutMs = 2000) {
  espSendRaw(cmd);
  return espWaitFor(expect, timeoutMs) == W_OK;
}

// ESP-AT needs \ before " , and \ inside quoted strings (SSIDs/passwords)
static void atEscape(const char* in, char* out, size_t n) {
  size_t j = 0;
  for (; *in && j + 2 < n; in++) {
    if (*in == '"' || *in == ',' || *in == '\\') out[j++] = '\\';
    out[j++] = *in;
  }
  out[j] = 0;
}

static uint32_t espBaud = ESP_BAUD;   // baud currently in use

static bool espInit() {
  DBG("[ESP] resetting...\n");
  espReady = wifiUp = tcpUp = false;

  if (ESP_RST_PIN >= 0) {
    digitalWrite(ESP_RST_PIN, LOW); delay(100); digitalWrite(ESP_RST_PIN, HIGH);
    winLen = 0; win[0] = 0;
    espWaitFor("ready", 5000);     // fine if it times out; we probe with AT next
  } else {
    espCmd("AT+RST", "ready", 5000);
  }
  delay(200);

  bool alive = false;
  for (int i = 0; i < 5 && !alive; i++) alive = espCmd("AT", "OK", 1000);
  if (!alive) {
    // Try every other common baud rate before giving up
    for (uint32_t b : ESP_BAUDS) {
      if (b == espBaud) continue;
      ESP_SERIAL.end(); ESP_SERIAL.begin(b); delay(50);
      for (int i = 0; i < 3 && !alive; i++) alive = espCmd("AT", "OK", 500);
      if (alive) { espBaud = b; break; }
    }
    if (!alive) {
      ESP_SERIAL.end(); ESP_SERIAL.begin(espBaud);
      DBG("[ESP] no reply to AT at any baud -- check GND shared with Teensy, TX->pin0 / RX->pin1, CH_PD high, supply voltage\n");
      return false;
    }
    DBG("[ESP] answered at %lu baud (set ESP_BAUD = %lu to skip the search)\n", (unsigned long)espBaud, (unsigned long)espBaud);
  }

  espCmd("ATE0");                  // no command echo
  // old 0.9.x firmware answers "no change" (not OK) if the mode is already 1
  if (!espCmd("AT+CWMODE=1") && !strstr(win, "no change")) { DBG("[ESP] CWMODE failed\n"); return false; }
  if (!espCmd("AT+CIPMUX=0")) { DBG("[ESP] CIPMUX failed\n"); return false; }
  if (espCmd("AT+GMR", "OK", 1000)) {           // log firmware version for debugging
    char* v = win; while (*v == '\r' || *v == '\n') v++;
    char* e = strstr(v, "\r\nOK"); if (e) *e = 0;
    DBG("[ESP] firmware: %s\n", v);
  }
  espReady = true;
  DBG("[ESP] ready\n");
  return true;
}

static bool wifiJoin() {
  char ssid[80], pass[140], cmd[240];
  atEscape(WIFI_SSID, ssid, sizeof ssid);
  atEscape(WIFI_PASS, pass, sizeof pass);
  snprintf(cmd, sizeof cmd, "AT+CWJAP=\"%s\",\"%s\"", ssid, pass);
  DBG("[NET] joining Wi-Fi \"%s\"...\n", WIFI_SSID);
  if (!espCmd(cmd, "OK", 20000)) { DBG("[NET] Wi-Fi join failed\n"); return false; }
  wifiUp = true;
  DBG("[NET] Wi-Fi connected\n");
  return true;
}

static bool sendLine(const char* msg);

static bool tcpConnect() {
  char cmd[96];
  snprintf(cmd, sizeof cmd, "AT+CIPSTART=\"TCP\",\"%s\",%u", PI_HOST, PI_PORT);
  espSendRaw(cmd);
  WaitResult r = espWaitFor("OK", 10000);
  if (r != W_OK && !strstr(win, "ALREADY CONNECT")) {
    DBG("[NET] TCP connect to %s:%u failed\n", PI_HOST, PI_PORT);
    return false;
  }
  tcpUp = true;
  DBG("[NET] TCP connected to %s:%u\n", PI_HOST, PI_PORT);

  char hello[160];
  snprintf(hello, sizeof hello,
           "{\"node\":\"%s\",\"token\":\"%s\",\"type\":\"hello\",\"fw\":\"%s\"}\n",
           NODE_ID, NODE_TOKEN, FW_VERSION);
  return sendLine(hello);
}

// Send one line over the open TCP link. Marks the link down on failure.
static bool sendLine(const char* msg) {
  if (!tcpUp) return false;
  size_t len = strlen(msg);
  char cmd[32];
  snprintf(cmd, sizeof cmd, "AT+CIPSEND=%u", (unsigned)len);
  if (!espCmd(cmd, ">", 2000)) { tcpUp = false; return false; }
  winLen = 0; win[0] = 0;
  ESP_SERIAL.write((const uint8_t*)msg, len);
  if (espWaitFor("SEND OK", 5000) != W_OK) { tcpUp = false; return false; }
  return true;
}

// ------------------------------------------------------- message senders ---
static void flushMotionQueue() {
  while (tcpUp && evTail != evHead) {
    const MotionEvt &e = evQ[evTail];
    char buf[200];
    snprintf(buf, sizeof buf,
             "{\"node\":\"%s\",\"token\":\"%s\",\"type\":\"motion\",\"seq\":%lu,\"state\":%u,\"age_ms\":%lu}\n",
             NODE_ID, NODE_TOKEN, (unsigned long)e.seq, e.state, (unsigned long)(millis() - e.t));
    if (!sendLine(buf)) return;     // keep it queued, retry after reconnect
    evTail = (evTail + 1) & 31;
  }
}

static void sendStatus() {
  char buf[320];
  uint8_t queued = (evHead - evTail) & 31;
  int n = snprintf(buf, sizeof buf,
      "{\"node\":\"%s\",\"token\":\"%s\",\"type\":\"status\",\"seq\":%lu,\"motion\":%d,"
      "\"motion_count\":%lu,\"uptime_s\":%lu,\"queued\":%u,\"dropped\":%lu",
      NODE_ID, NODE_TOKEN, (unsigned long)++seqCounter, irStable ? 1 : 0,
      (unsigned long)motionCount, (unsigned long)(millis() / 1000), queued, (unsigned long)droppedEvts);
#if USE_MIC
  int pp, rms; takeMicStats(pp, rms);
  n += snprintf(buf + n, sizeof buf - n, ",\"sound_pp\":%d,\"sound_rms\":%d", pp, rms);
#endif
  snprintf(buf + n, sizeof buf - n, "}\n");
  sendLine(buf);
}

// ------------------------------------------------------------ passthrough ---
#if PASSTHROUGH_MODE
static void passthroughLoop() {
  Serial.println("PASSTHROUGH: type AT commands (Serial Monitor: 115200, Both NL & CR)");
  for (;;) {
    while (Serial.available())     ESP_SERIAL.write(Serial.read());
    while (ESP_SERIAL.available()) Serial.write(ESP_SERIAL.read());
  }
}
#endif

// ----------------------------------------------------------- setup/loop ---
static uint8_t espRxExtra[1024];   // bigger RX buffer so ESP bursts are never lost

void setup() {
  Serial.begin(115200);
  uint32_t t0 = millis();
  while (!Serial && millis() - t0 < 2000) {}   // wait briefly for USB monitor, don't block headless

  pinMode(LED_BUILTIN, OUTPUT);
  if (ESP_RST_PIN >= 0) { pinMode(ESP_RST_PIN, OUTPUT); digitalWrite(ESP_RST_PIN, HIGH); }

  ESP_SERIAL.begin(ESP_BAUD);
  ESP_SERIAL.addMemoryForRead(espRxExtra, sizeof espRxExtra);

#if PASSTHROUGH_MODE
  passthroughLoop();
#endif

  pinMode(IR_PIN, IR_ACTIVE_HIGH ? INPUT_PULLDOWN : INPUT_PULLUP);  // unplugged sensor reads "idle"
  attachInterrupt(digitalPinToInterrupt(IR_PIN), irISR, CHANGE);

#if USE_MIC
  analogReadResolution(12);
  analogReadAveraging(1);
  micTimer.begin(micISR, MIC_SAMPLE_US);
#endif

  DBG("\nTeensy sensor node %s fw %s -> %s:%u\n", NODE_ID, FW_VERSION, PI_HOST, PI_PORT);
  if (IR_WARMUP_MS) DBG("[IR] warming up for %lu s\n", (unsigned long)(IR_WARMUP_MS / 1000));
}

void loop() {
  static uint32_t lastTry = 0, lastStatus = 0;
  static uint8_t  wifiFails = 0, tcpFails = 0, rejoins = 0;
  uint32_t now = millis();

  espPoll();
  processIr();

  if (!espReady) {
    if (now - lastTry >= 5000 || lastTry == 0) {
      lastTry = now;
      espInit();
      wifiFails = tcpFails = 0;
    }
  } else if (!wifiUp) {
    if (now - lastTry >= 5000) {
      lastTry = millis();
      if (wifiJoin()) wifiFails = 0;
      else if (++wifiFails >= 3) espReady = false;          // escalate: full ESP reset
    }
  } else if (!tcpUp) {
    if (now - lastTry >= 3000) {
      lastTry = millis();
      if (tcpConnect()) { tcpFails = 0; rejoins = 0; lastStatus = 0; }
      else if (++tcpFails >= 3) {                 // escalate: rejoin Wi-Fi, then full ESP reset
        tcpFails = 0;
        if (++rejoins >= 3) { rejoins = 0; espReady = false; }
        else wifiUp = false;
      }
    }
  } else {
    flushMotionQueue();
    if (tcpUp && millis() - lastStatus >= STATUS_INTERVAL_MS) {
      lastStatus = millis();
      sendStatus();
    }
  }
}