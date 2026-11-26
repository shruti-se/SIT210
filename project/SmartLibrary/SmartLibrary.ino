#include <SPI.h>
#include <MFRC522.h>
#include <Servo.h>
#include <WiFiNINA.h>
#include <PubSubClient.h>
#include "secrets.h"

// 1. PIN CONFIGURATION
#define SS_ENTRY       10
#define RST_ENTRY      9

#define SS_EXIT        8
#define RST_EXIT       7

#define SERVO_PIN      3
#define IR_PIN         4
#define BUZZER_PIN     6
#define EMERGENCY_PIN  2

#define IR_TRIGGER_STATE LOW

#define GATE_CLOSED   90
#define GATE_OPEN     0

// 2. NETWORK CONFIGURATION

const char* WIFI_SSID = SECRET_WIFI_SSID;
const char* WIFI_PASSWORD = SECRET_WIFI_PASSWORD;

const char* MQTT_BROKER = SECRET_MQTT_BROKER;
const int MQTT_PORT = SECRET_MQTT_PORT;

const char* MQTT_CLIENT_ID = "Nano33IoT_LibraryGate";

const char* TOPIC_CONTROL = "library/door/control";
const char* TOPIC_ENTRY = "library/rfid/entry";
const char* TOPIC_EXIT = "library/rfid/exit";
const char* TOPIC_TIMEOUT = "library/door/timeout";
const char* TOPIC_PASSAGE_SUCCESS = "library/door/passage/success";
const char* TOPIC_EMERGENCY = "library/door/emergency";
const char* TOPIC_ALERT = "library/door/alert";

const unsigned long WIFI_RETRY_MS = 10000;
const unsigned long MQTT_RETRY_MS = 3000;


// 3. TIMING CONFIGURATION 

const unsigned long ENTRY_PASSAGE_WINDOW_MS = 10000;
const unsigned long EXIT_PASSAGE_WINDOW_MS = 5000;
const unsigned long IR_DEBOUNCE_MS = 80;

const unsigned long OBSTRUCTION_MS = 7000;
const unsigned long TAILGATE_WINDOW_MS = 450;

const unsigned long BREACH_WINDOW_MS = 2000;

const unsigned long RFID_COOLDOWN_MS = 3000;

const unsigned long ARM_DELAY_MS = 2000;
const unsigned long ARM_FALLBACK_MS = 30000;

const unsigned long NORMAL_HOLDOFF_MS = 300;
const unsigned long EMERGENCY_HOLDOFF_MS = 1500;

const unsigned long EMERGENCY_DEBOUNCE_MS = 150;

// 4. HARDWARE OBJECTS

MFRC522 readerEntry(SS_ENTRY, RST_ENTRY);
MFRC522 readerExit(SS_EXIT, RST_EXIT);

Servo gateServo;

WiFiClient wifiClient;
PubSubClient mqttClient(wifiClient);

// 5. DOOR COMMANDS

enum DoorCommand {
  CMD_NONE,
  CMD_UNLOCK,
  CMD_DENIED
};

DoorCommand pendingCmd = CMD_NONE;


// 6. BUZZER MODES

enum BuzzerMode {
  BUZZER_OFF,
  BUZZER_OBSTRUCTION,
  BUZZER_BREACH
};

BuzzerMode buzzerMode = BUZZER_OFF;

bool buzzerPhaseOn = false;
unsigned long buzzerPhaseAt = 0;

// 7. RFID COOLDOWN TABLE
const int COOLDOWN_SLOTS = 8;

struct CooldownEntry {
  String uid;
  unsigned long timestamp;
  bool occupied;
};

CooldownEntry cooldownTable[COOLDOWN_SLOTS];

bool pollEntryNext = true;

String lastUid = "";
bool lastScanWasExit = false;

// 8. CONNECTION STATE

unsigned long lastWifiAttempt = 0;
unsigned long lastMqttAttempt = 0;

bool wifiWasConnected = false;
bool mqttWasConnected = false;

// 9. DOOR AND PASSAGE STATE
bool isDoorOpen = false;


// 10. IR SENSOR STATE
bool irArmed = false;

unsigned long bootAtMs = 0;
unsigned long armAtMs = 0;

unsigned long alarmHoldoffUntil = 0;

bool holdoffActive = false;

int irRawState = HIGH;
int irStableState = HIGH;

unsigned long irLastChangeMs = 0;

// 11. BREACH ALARM STATE
bool breachActive = false;
bool breachLatched = false;

unsigned long breachStartedAt = 0;

// 12. EMERGENCY STATE
bool emergencyActive = false;
bool securityAlertPending = false;

bool emergencyPublishPending = false;

unsigned long emergencyLowSince = 0;
unsigned long emergencyReleaseAt = 0;

// 13. FUNCTION PROTOTYPES
void initializeRFID();
void initializeCooldownTable();

void maintainConnections();
void mqttPump();
void mqttCallback(char* topic, byte* payload, unsigned int length);

void service();
void pollRFID();

String readUID(MFRC522& reader);
void pollReader(MFRC522& reader, const char* topic);

bool isUIDInCooldown(const String& uid);
void updateCooldown(const String& uid);

void resetIRFilters();
void updateIRFilter();
bool waitForIRState(int targetState, unsigned long timeout);

void runPassage();
void publishPassageEvent(const char* topic);
void openDoor();
void closeDoor();
void closeDoorWithHoldoff(unsigned long holdoff);

void armIRAlarms();
void triggerBreach();
void serviceBreach();

void startBuzzer(BuzzerMode mode);
void silenceBuzzer();
void serviceBuzzer();
void beepTwice();

void updateEmergency();
void beginEmergency();
void finishEmergency();

void pumpDuringWait();
bool deadlineReached(unsigned long deadline);

void publishEmergencyIfPending();
void publishSecurityAlertIfPending();

// 14. SETUP
void setup() {

  pinMode(BUZZER_PIN, OUTPUT);
  digitalWrite(BUZZER_PIN, LOW);
  noTone(BUZZER_PIN);

  // Serial
  Serial.begin(115200);


  // GPIO
  pinMode(IR_PIN, INPUT_PULLUP);
  pinMode(EMERGENCY_PIN, INPUT_PULLUP);


  // RFID chip-select pins must be HIGH before SPI.begin().
  pinMode(SS_ENTRY, OUTPUT);
  pinMode(SS_EXIT, OUTPUT);

  digitalWrite(SS_ENTRY, HIGH);
  digitalWrite(SS_EXIT, HIGH);


  // SPI
  SPI.begin();


  // Servo
  gateServo.attach(SERVO_PIN);
  gateServo.write(GATE_CLOSED);

  isDoorOpen = false;


  // Initialize readers.
  initializeRFID();


  // Cooldown table.
  initializeCooldownTable();


  // IR initialization.
  bootAtMs = millis();

  armAtMs = bootAtMs + ARM_DELAY_MS;

  irArmed = false;

  resetIRFilters();


  // MQTT initialization.
  mqttClient.setServer(MQTT_BROKER, MQTT_PORT);
  mqttClient.setCallback(mqttCallback);

  mqttClient.setKeepAlive(15);
  mqttClient.setSocketTimeout(3);



  lastWifiAttempt = millis();
  lastMqttAttempt = millis();

  Serial.println();
  Serial.println("Checking WiFi module...");

  if (WiFi.status() == WL_NO_MODULE) {
    Serial.println("ERROR: WiFiNINA module not detected.");
    Serial.println("Check the Nano 33 IoT WiFi firmware/module.");
  }
  else {
    Serial.print("Starting WiFi connection to: ");
    Serial.println(WIFI_SSID);

    int initialWiFiResult = WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

    Serial.print("WiFi.begin() returned: ");
    Serial.println(initialWiFiResult);
  }

  Serial.println(" SMART LIBRARY ACCESS NODE");

  Serial.println("Arduino Nano 33 IoT initialized." + "Gate: CLOSED" +"Entry RFID: INITIALIZED" + "Exit RFID: INITIALIZED" + "IR alarm: WAITING FOR ARMING" + "Emergency exit: ENABLED" + "System startup complete.");

}

// 15. MAIN LOOP
void loop() {

  service();

}

// 16. MAIN SERVICE
void service() {

  maintainConnections();

  mqttPump();

  updateIRFilter();

  armIRAlarms();

  serviceBuzzer();

  serviceBreach();


  // Emergency has priority over normal operations.

  if (emergencyActive) {
    return;
  }


  // Process MQTT commands only when the gate is closed.

  if (!isDoorOpen && pendingCmd != CMD_NONE) {

    DoorCommand command = pendingCmd;

    pendingCmd = CMD_NONE;

    if (command == CMD_UNLOCK) {

      Serial.println("MQTT command: UNLOCK");

      breachActive = false;
      breachLatched = false;

      silenceBuzzer();

      runPassage();

      // Explicitly clear any command received
      // while runPassage() was servicing MQTT.

      pendingCmd = CMD_NONE;

    }

    else if (command == CMD_DENIED) {

      Serial.println("Access denied");

    }

  }


  // Alternate RFID readers.

  if (!isDoorOpen && !emergencyActive) {

    pollRFID();

  }

}

// 17. RFID INITIALIZATION
void initializeRFID() {

  Serial.println();
  Serial.println("Initializing RFID readers...");


  // Keep exit reader isolated.

  digitalWrite(SS_EXIT, HIGH);
  digitalWrite(SS_ENTRY, HIGH);

  readerEntry.PCD_Init();

  delay(5);

  digitalWrite(SS_EXIT, HIGH);

  readerEntry.PCD_AntennaOn();

  Serial.println();
  Serial.println("ENTRY RFID FIRMWARE:");

  readerEntry.PCD_DumpVersionToSerial();

  byte entryVersion = readerEntry.PCD_ReadRegister(
    readerEntry.VersionReg
  );

  if (entryVersion == 0x00 || entryVersion == 0xFF) {

    Serial.println("WARNING: Entry RFID communication error.");

  }


  // Keep entry reader isolated.

  digitalWrite(SS_ENTRY, HIGH);
  digitalWrite(SS_EXIT, HIGH);

  readerExit.PCD_Init();

  delay(5);

  digitalWrite(SS_ENTRY, HIGH);

  readerExit.PCD_AntennaOn();

  Serial.println();
  Serial.println("EXIT RFID FIRMWARE:");

  readerExit.PCD_DumpVersionToSerial();

  byte exitVersion = readerExit.PCD_ReadRegister(
    readerExit.VersionReg
  );

  if (exitVersion == 0x00 || exitVersion == 0xFF) {

    Serial.println("WARNING: Exit RFID communication error.");

  }


  digitalWrite(SS_ENTRY, HIGH);
  digitalWrite(SS_EXIT, HIGH);

  Serial.println();
  Serial.println("RFID readers initialized.");

}

// 18. COOLDOWN TABLE INITIALIZATION

void initializeCooldownTable() {

  for (int i = 0; i < COOLDOWN_SLOTS; i++) {

    cooldownTable[i].uid = "";
    cooldownTable[i].timestamp = 0;
    cooldownTable[i].occupied = false;

  }

}

// 19. WIFI AND MQTT CONNECTION MANAGEMENT

void maintainConnections() {

  unsigned long now = millis();
  int wifiStatus = WiFi.status();

  // WiFi module unavailable.
  if (wifiStatus == WL_NO_MODULE) {

    if (wifiWasConnected || mqttWasConnected) {
      Serial.println("ERROR: WiFi module unavailable.");
    }

    wifiWasConnected = false;
    mqttWasConnected = false;
    return;
  }

  // WiFi is not connected yet.
  if (wifiStatus != WL_CONNECTED) {

    if (wifiWasConnected) {
      Serial.println("WiFi connection lost.");
      wifiWasConnected = false;
      mqttWasConnected = false;
      mqttClient.disconnect();
    }

    // WL_IDLE_STATUS means the WiFi driver is changing state.
    // The initial WiFi.begin() is already issued in setup().
    // Do not repeatedly restart the connection while it is idle.
    if (wifiStatus == WL_IDLE_STATUS) {
      return;
    }

    // Retry when the driver reports a disconnected/failed state.
    if (now - lastWifiAttempt >= WIFI_RETRY_MS) {

      lastWifiAttempt = now;

      Serial.print("WiFi not connected. Status = ");
      Serial.println(wifiStatus);
      Serial.println("Restarting WiFi connection...");

      WiFi.disconnect();
      delay(100);

      int statusAfterDisconnect = WiFi.status();

      if (statusAfterDisconnect != WL_IDLE_STATUS &&
          statusAfterDisconnect != WL_NO_MODULE) {

        int retryResult = WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

        Serial.print("WiFi.begin() retry returned: ");
        Serial.println(retryResult);
      }
      else {
        Serial.print("WiFi driver is not ready for retry. Status = ");
        Serial.println(statusAfterDisconnect);
      }
    }

    return;
  }

  // WiFi connected.
  if (!wifiWasConnected) {

    wifiWasConnected = true;

    Serial.println();
    Serial.println("WiFi connected successfully!");
    Serial.print("IP address: ");
    Serial.println(WiFi.localIP());
    Serial.print("Signal strength (RSSI): ");
    Serial.println(WiFi.RSSI());

    // Start MQTT attempts immediately after WiFi becomes available.
    lastMqttAttempt = now - MQTT_RETRY_MS;
  }

  // MQTT connection and reconnection.
  if (!mqttClient.connected()) {

    mqttWasConnected = false;

    if (now - lastMqttAttempt >= MQTT_RETRY_MS) {

      lastMqttAttempt = now;

      Serial.println();
      Serial.println("Connecting to MQTT broker...");
      Serial.print("Broker: ");
      Serial.print(MQTT_BROKER);
      Serial.print(":");
      Serial.println(MQTT_PORT);
      Serial.print("Client ID: ");
      Serial.println(MQTT_CLIENT_ID);

      if (mqttClient.connect(MQTT_CLIENT_ID)) {

        mqttWasConnected = true;
        Serial.println("MQTT connected successfully!");

        bool controlSubscribed = mqttClient.subscribe(TOPIC_CONTROL);
        bool emergencySubscribed = mqttClient.subscribe(TOPIC_EMERGENCY);
        Serial.println(controlSubscribed ? "Subscribed to door control." : "ERROR: control subscription failed.");
        Serial.println(emergencySubscribed ? "Subscribed to retained emergency state." : "ERROR: emergency subscription failed.");
      }
      else {
        Serial.print("MQTT connection failed. State/rc = ");
        Serial.println(mqttClient.state());
      }
    }
  }
  else if (!mqttWasConnected) {

    mqttWasConnected = true;

    bool controlSubscribed = mqttClient.subscribe(TOPIC_CONTROL);
    bool emergencySubscribed = mqttClient.subscribe(TOPIC_EMERGENCY);
    Serial.println(controlSubscribed ? "MQTT control subscription restored." : "MQTT control subscription failed.");
    Serial.println(emergencySubscribed ? "Emergency-state subscription restored." : "Emergency-state subscription failed.");
  }
}

// 20. MQTT CALLBACK
void mqttCallback(
  char* topic,
  byte* payload,
  unsigned int length
) {

  String message = "";

  for (unsigned int i = 0; i < length; i++) {

    message += (char)payload[i];

  }


  message.trim(); 

  // Remove leading unwanted characters.

  while (message.length() > 0) {

    char c = message.charAt(0);

    if (
      c == '"' ||
      c == '\r' ||
      c == '\n' ||
      c == ' ' ||
      c == '\t'
    ) {

      message.remove(0, 1);

    }

    else {
      break;
    }

  }


  // Remove trailing unwanted characters.

  while (message.length() > 0) {

    int last = message.length() - 1;

    char c = message.charAt(last);

    if (
      c == '"' ||
      c == '\r' ||
      c == '\n' ||
      c == ' ' ||
      c == '\t'
    ) {

      message.remove(last, 1);

    }

    else {
      break;
    }

  }


  // Restore a previously latched emergency state after an Arduino reconnect.
  if (strcmp(topic, TOPIC_EMERGENCY) == 0) {
    if (message == "TRIGGERED" && !emergencyActive) {
      beginEmergency();
    }
    return;
  }

  if (strcmp(topic, TOPIC_CONTROL) != 0) {
    return;
  }

  // Flask verifies the emergency reset key before publishing this command.
  // The key itself is never sent to or stored on the Arduino.
  if (message == "RESET_EMERGENCY") {
    if (emergencyActive) {
      finishEmergency();
    }
    return;
  }

  // Ignore every normal command while the door is open or emergency is active.
  if (isDoorOpen || emergencyActive) {
    return;
  }

  // UID-aware unlock command: UNLOCK|ENTRY|UID or UNLOCK|EXIT|UID.
  // This also supports manual Member ID entry, where Flask resolves the UID.
  if (message.startsWith("UNLOCK|")) {
    int firstSeparator = message.indexOf('|');
    int secondSeparator = message.indexOf('|', firstSeparator + 1);

    if (firstSeparator >= 0 && secondSeparator > firstSeparator) {
      String direction = message.substring(firstSeparator + 1, secondSeparator);
      String commandUID = message.substring(secondSeparator + 1);
      direction.trim();
      commandUID.trim();
      direction.toUpperCase();
      commandUID.toUpperCase();

      if ((direction == "ENTRY" || direction == "EXIT") && commandUID.length() > 0) {
        lastUid = commandUID;
        lastScanWasExit = (direction == "EXIT");
        pendingCmd = CMD_UNLOCK;
        Serial.print("UID-aware MQTT unlock accepted for ");
        Serial.print(direction);
        Serial.print(" UID: ");
        Serial.println(lastUid);
      }
    }
    return;
  }

  // Backward compatibility with existing simple UNLOCK commands.
  if (message == "UNLOCK") {
    pendingCmd = CMD_UNLOCK;
  }
  else if (message == "DENIED") {
    pendingCmd = CMD_DENIED;
  }

}

// 21. MQTT SERVICE
void mqttPump() {

  if (mqttClient.connected()) {

    mqttClient.loop();

  }


  // Retry emergency event publication if necessary.

  publishEmergencyIfPending();
  publishSecurityAlertIfPending();


  // Always monitor emergency button.

  updateEmergency();

}


void publishEmergencyIfPending() {

  if (
    emergencyPublishPending &&
    mqttClient.connected()
  ) {

    if (
      mqttClient.publish(
        TOPIC_EMERGENCY,
        "TRIGGERED",
        true  // retain emergency state for the dashboard after reconnects
      )
    ) {

      emergencyPublishPending = false;

      Serial.println("Emergency event published.");

    }

    else {

      Serial.println("Emergency MQTT publication failed.");

    }

  }

}

// 22. RFID UID CONVERSION
String readUID(MFRC522& reader) {

  String uid = "";

  for (byte i = 0; i < reader.uid.size; i++) {

    if (reader.uid.uidByte[i] < 0x10) {

      uid += "0";

    }

    uid += String(reader.uid.uidByte[i], HEX);

    if (i < reader.uid.size - 1) {

      uid += " ";

    }

  }

  uid.toUpperCase();

  return uid;

}


// 23. RFID COOLDOWN CHECK
bool isUIDInCooldown(const String& uid) {

  unsigned long now = millis();

  for (int i = 0; i < COOLDOWN_SLOTS; i++) {

    if (
      cooldownTable[i].occupied &&
      cooldownTable[i].uid == uid
    ) {

      return (
        now - cooldownTable[i].timestamp
        < RFID_COOLDOWN_MS
      );

    }

  }

  return false;

}

// 24. RFID COOLDOWN UPDATE
void updateCooldown(const String& uid) {

  unsigned long now = millis();

  int selectedSlot = -1;


  // Existing UID.

  for (int i = 0; i < COOLDOWN_SLOTS; i++) {

    if (
      cooldownTable[i].occupied &&
      cooldownTable[i].uid == uid
    ) {

      selectedSlot = i;
      break;

    }

  }


  // Find empty slot.

  if (selectedSlot == -1) {

    for (int i = 0; i < COOLDOWN_SLOTS; i++) {

      if (!cooldownTable[i].occupied) {

        selectedSlot = i;
        break;

      }

    }

  }

  // Evict oldest entry if table is full.

  if (selectedSlot == -1) {

    unsigned long oldestAge = 0;

    for (int i = 0; i < COOLDOWN_SLOTS; i++) {

      unsigned long age =
        now - cooldownTable[i].timestamp;

      if (age >= oldestAge) {

        oldestAge = age;
        selectedSlot = i;

      }

    }

  }


  cooldownTable[selectedSlot].uid = uid;
  cooldownTable[selectedSlot].timestamp = now;
  cooldownTable[selectedSlot].occupied = true;

}

// 25. RFID READER POLLING
void pollRFID() {

  if (pollEntryNext) {

    pollReader(readerEntry, TOPIC_ENTRY);

  }

  else {

    pollReader(readerExit, TOPIC_EXIT);

  }

  pollEntryNext = !pollEntryNext;

}


void pollReader(
  MFRC522& reader,
  const char* topic
) {

  // Explicitly isolate the inactive reader.

  if (&reader == &readerEntry) {

    digitalWrite(SS_EXIT, HIGH);

  }

  else {

    digitalWrite(SS_ENTRY, HIGH);

  }


  if (!reader.PICC_IsNewCardPresent()) {

    return;

  }


  if (!reader.PICC_ReadCardSerial()) {

    Serial.println("RFID detected but UID read failed.");

    reader.PCD_StopCrypto1();

    return;

  }


  String uid = readUID(reader);


  // Release card communication.

  reader.PICC_HaltA();

  reader.PCD_StopCrypto1();


  Serial.println();
  Serial.println("========== RFID SCAN ==========");

  Serial.print("Reader: ");

  if (&reader == &readerEntry) {

    Serial.println("ENTRY");

  }

  else {

    Serial.println("EXIT");

  }

  Serial.print("UID: ");

  Serial.println(uid);


  // Cooldown check.

  if (isUIDInCooldown(uid)) {

    Serial.println("Scan ignored: UID cooldown active.");

    return;

  }


  // MQTT offline: do not consume cooldown.

  if (!mqttClient.connected()) {

    Serial.println("Scan dropped: MQTT offline");

    return;

  }


  // Publish UID.

  if (mqttClient.publish(topic, uid.c_str())) {

    Serial.println("UID published successfully.");

    updateCooldown(uid);

    lastUid = uid;
    lastScanWasExit = (&reader == &readerExit);

  }

  else {

    Serial.println("RFID MQTT publication failed.");

  }


}

// 26. IR FILTER RESET
void resetIRFilters() {

  int current = digitalRead(IR_PIN);

  irRawState = current;
  irStableState = current;

  irLastChangeMs = millis();

}

// 27. IR DEBOUNCE FILTER
void updateIRFilter() {

  int reading = digitalRead(IR_PIN);

  unsigned long now = millis();


  // Detect raw transition.

  if (reading != irRawState) {

    irRawState = reading;

    irLastChangeMs = now;

  }


  // Accept only after 80 ms stability.

  if (
    irRawState != irStableState &&
    now - irLastChangeMs >= IR_DEBOUNCE_MS
  ) {

    irStableState = irRawState;

  }

}

// 28. WAIT FOR DEBOUNCED IR STATE
bool waitForIRState(
  int targetState,
  unsigned long timeout
) {

  unsigned long startedAt = millis();

  while (millis() - startedAt < timeout) {

    pumpDuringWait();

    if (emergencyActive) {

      return false;

    }

    updateIRFilter();

    serviceBuzzer();


    if (irStableState == targetState) {

      return true;

    }

    delay(1);

  }

  return false;

}

// 29. SERVICE DURING BLOCKING OPERATIONS
void pumpDuringWait() {

  maintainConnections();

  mqttPump();

}


// 30. WRAP-SAFE DEADLINE COMPARISON

bool deadlineReached(unsigned long deadline) {

  return (int32_t)(millis() - deadline) >= 0;

}

// 31. GATE CONTROL
void openDoor() {

  gateServo.write(GATE_OPEN);

  isDoorOpen = true;

  Serial.println("Gate OPEN");

}


void closeDoor() {

  closeDoorWithHoldoff(NORMAL_HOLDOFF_MS);

}

void closeDoorWithHoldoff(unsigned long holdoff) {

  // Absolute interlock: normal passage/timeout logic cannot close the gate
  // while emergency mode is latched.
  if (emergencyActive) {
    gateServo.write(GATE_OPEN);
    isDoorOpen = true;
    Serial.println("Close command blocked: emergency mode is active.");
    return;
  }

  gateServo.write(GATE_CLOSED);

  isDoorOpen = false;

  alarmHoldoffUntil = millis() + holdoff;

  holdoffActive = true;

  Serial.println("Gate CLOSED");

}

// PASSAGE EVENT PUBLICATION
// Payload format: ENTRY|UID or EXIT|UID
void publishPassageEvent(const char* topic) {

  if (!mqttClient.connected() || lastUid.length() == 0) {
    Serial.println("Passage event could not be published: MQTT/UID unavailable.");
    return;
  }

  String payload = lastScanWasExit ? "EXIT|" : "ENTRY|";
  payload += lastUid;

  if (mqttClient.publish(topic, payload.c_str())) {
    Serial.print("Passage event published: ");
    Serial.println(payload);
  }
  else {
    Serial.println("Passage event MQTT publication failed.");
  }
}

// 32. PASSAGE STATE MACHINE
void runPassage() {

  Serial.println();
  Serial.println("========== PASSAGE START ==========");


  // STEP 1: Open gate.

  openDoor();

  resetIRFilters();

  unsigned long passageStartedAt = millis();

  Serial.println("Waiting for IR beam break...");


  // STEP 2: Wait for beam break.

  unsigned long passageWindow = lastScanWasExit
    ? EXIT_PASSAGE_WINDOW_MS
    : ENTRY_PASSAGE_WINDOW_MS;

  Serial.print("Passage direction: ");
  Serial.println(lastScanWasExit ? "EXIT" : "ENTRY");
  Serial.print("Passage window (ms): ");
  Serial.println(passageWindow);

  bool beamBroken = waitForIRState(
    IR_TRIGGER_STATE,
    passageWindow
  );


  if (emergencyActive) {
    return;
  }


  // STEP 3: Passage timeout.

  if (!beamBroken) {

    Serial.println("Passage timeout.");

    closeDoor();

    if (mqttClient.connected() && lastUid.length() > 0) {

      publishPassageEvent(TOPIC_TIMEOUT);

      Serial.println("Passage timeout event published.");

    }

    else {

      Serial.println("Timeout event could not be published.");

    }

    Serial.println("========== PASSAGE END ==========");

    return;

  }


  Serial.println("IR beam broken.");

  silenceBuzzer();


  // STEP 4: Wait for beam clear.

  Serial.println("Waiting for IR beam clear...");

  unsigned long obstructionStartedAt = millis();

  bool obstruction = false;


  while (true) {

    pumpDuringWait();

    if (emergencyActive) {
      return;
    }

    updateIRFilter();

    serviceBuzzer();


    if (irStableState != IR_TRIGGER_STATE) {

      break;

    }


    if (
      !obstruction &&
      millis() - obstructionStartedAt >= OBSTRUCTION_MS
    ) {

      obstruction = true;

      Serial.println("Obstruction detected.");

      startBuzzer(BUZZER_OBSTRUCTION);

    }

    delay(1);

  }


  // STEP 5: Beam clear.

  silenceBuzzer();

  Serial.println("IR beam cleared.");

  // Do not perform tailgating detection after obstruction.

  if (obstruction) {

    Serial.println("Obstruction resolved.");

    closeDoor();

    // The beam was broken and cleared, so the member physically passed.
    publishPassageEvent(TOPIC_PASSAGE_SUCCESS);

    Serial.println("========== PASSAGE END ==========");

    return;

  }
  // STEP 6: Tailgating detection.

  Serial.println("Starting tailgating detection...");

  resetIRFilters();

  unsigned long tailgateStartedAt = millis();

  bool tailgate = false;


  while (
    millis() - tailgateStartedAt < TAILGATE_WINDOW_MS ||
    digitalRead(IR_PIN) == IR_TRIGGER_STATE
  ) {

    pumpDuringWait();

    if (emergencyActive) {
      return;
    }

    updateIRFilter();


    // A debounced beam break during the observation
    // period indicates a second passage.

    if (irStableState == IR_TRIGGER_STATE) {

      tailgate = true;

    }

    delay(1);

  }


  // STEP 7: Close gate.

  closeDoor();

  // Only publish success after the IR beam has been broken and cleared.
  publishPassageEvent(TOPIC_PASSAGE_SUCCESS);


  // STEP 8: Tailgating response.

  if (tailgate) {

    Serial.println("Tailgating detected!");

    beepTwice();

  }

  else {

    Serial.println("Passage completed successfully.");

  }


  Serial.println("========== PASSAGE END ==========");

}

// 33. BUZZER MANAGEMENT
void startBuzzer(BuzzerMode mode) {

  if (buzzerMode == mode) {

    return;

  }


  // Reset previous alarm phase.

  silenceBuzzer();


  buzzerMode = mode;

  buzzerPhaseOn = true;

  buzzerPhaseAt = millis();

  digitalWrite(BUZZER_PIN, HIGH);

}


void silenceBuzzer() {

  buzzerMode = BUZZER_OFF;

  buzzerPhaseOn = false;

  digitalWrite(BUZZER_PIN, LOW);

  noTone(BUZZER_PIN);

}


void serviceBuzzer() {

  if (buzzerMode == BUZZER_OFF) {
    return;
  }


  unsigned long now = millis();

  unsigned long duration;


  if (buzzerMode == BUZZER_OBSTRUCTION) {

    duration = 150;

  }

  else {

    duration = buzzerPhaseOn ? 100 : 150;

  }


  if (now - buzzerPhaseAt >= duration) {

    buzzerPhaseAt = now;

    buzzerPhaseOn = !buzzerPhaseOn;

    digitalWrite(
      BUZZER_PIN,
      buzzerPhaseOn ? HIGH : LOW
    );

  }

}

// 34. TWO SHORT TAILGATING BEEPS
void beepTwice() {

  silenceBuzzer();


  for (int i = 0; i < 2; i++) {

    digitalWrite(BUZZER_PIN, HIGH);

    unsigned long startedAt = millis();

    while (millis() - startedAt < 100) {

      pumpDuringWait();

      if (emergencyActive) {

        silenceBuzzer();

        return;

      }

      delay(1);

    }


    digitalWrite(BUZZER_PIN, LOW);

    startedAt = millis();

    while (millis() - startedAt < 100) {

      pumpDuringWait();

      if (emergencyActive) {

        silenceBuzzer();

        return;

      }

      delay(1);

    }

  }

  silenceBuzzer();

}

// 35. IR ALARM ARMING
void armIRAlarms() {

  if (irArmed) {
    return;
  }


  unsigned long now = millis();


  // Normal boot-based arming.

  bool normalArm =
    armAtMs != 0 &&
    deadlineReached(armAtMs);


  // Fallback arming after 30 seconds.

  bool fallbackArm =
    now - bootAtMs >= ARM_FALLBACK_MS;


  if (normalArm || fallbackArm) {

    irArmed = true;

    resetIRFilters();

    Serial.println("IR breach alarms ARMED.");

  }

}

// 36. BREACH ALARM
void triggerBreach() {

  if (breachActive || breachLatched) {
    return;
  }


  breachActive = true;

  breachLatched = true;

  breachStartedAt = millis();


  Serial.println();
  Serial.println("WARNING: CLOSED-DOOR BREACH DETECTED!");

  // Queue an alert for Flask. The MQTT service retries if the broker is offline.
  securityAlertPending = true;

  startBuzzer(BUZZER_BREACH);

}


void publishSecurityAlertIfPending() {

  if (securityAlertPending && mqttClient.connected()) {

    if (mqttClient.publish(TOPIC_ALERT, "TAILGATING", false)) {
      securityAlertPending = false;
      Serial.println("Tailgating/buzzer alert published to Flask.");
    }

  }

}


void serviceBreach() {

  if (isDoorOpen || emergencyActive) {
    return;
  }


  if (!irArmed) {
    return;
  }


  // Enforce gate-close and emergency holdoff.

  if (holdoffActive) {

    if (!deadlineReached(alarmHoldoffUntil)) {

      return;

    }

    holdoffActive = false;

  }


  // Reset the breach latch only after the beam clears.

  if (irStableState != IR_TRIGGER_STATE) {

    breachLatched = false;

  }


  // Trigger only once per continuous beam-break event.

  if (
    !breachActive &&
    !breachLatched &&
    irStableState == IR_TRIGGER_STATE
  ) {

    triggerBreach();

  }


  // Maintain the breach alarm for 2000 ms.

  if (breachActive) {

    if (
      millis() - breachStartedAt >= BREACH_WINDOW_MS
    ) {

      breachActive = false;

      silenceBuzzer();

      Serial.println("Breach alarm window completed.");

    }

  }

}

// 37. EMERGENCY EXIT ACTIVATION
void beginEmergency() {

  if (emergencyActive) {
    return;
  }


  emergencyActive = true;

  emergencyReleaseAt = 0;

  pendingCmd = CMD_NONE;


  // Clear active alarms.

  breachActive = false;

  breachLatched = false;

  silenceBuzzer();


  // Open gate immediately.

  openDoor();


  Serial.println();

  Serial.println("EMERGENCY EXIT");

  // Queue event for MQTT publication.
  // Emergency operation does not depend on connectivity.

  emergencyPublishPending = true;

  publishEmergencyIfPending();

}

// 38. EMERGENCY BUTTON MONITORING
void updateEmergency() {

  unsigned long now = millis();
  int reading = digitalRead(EMERGENCY_PIN);

  // Once activated, emergency mode remains latched regardless of button
  // release, RFID activity, MQTT commands, passage timers, or IR state.
  if (emergencyActive) {
    if (!isDoorOpen) {
      gateServo.write(GATE_OPEN);
      isDoorOpen = true;
    }
    return;
  }

  // Debounce the normally-open push button wired to INPUT_PULLUP.
  if (reading == LOW) {
    if (emergencyLowSince == 0) {
      emergencyLowSince = now;
    } else if (now - emergencyLowSince >= EMERGENCY_DEBOUNCE_MS) {
      beginEmergency();
      emergencyLowSince = 0;
    }
  } else {
    emergencyLowSince = 0;
  }
}

// 39. EMERGENCY EXIT COMPLETION
void finishEmergency() {

  if (!emergencyActive) {
    return;
  }

  Serial.println("Authorized admin emergency reset received.");

  silenceBuzzer();
  breachActive = false;
  breachLatched = false;
  pendingCmd = CMD_NONE;

  // Clear the latch only after the authorized reset command.
  emergencyActive = false;
  emergencyLowSince = 0;
  emergencyReleaseAt = 0;

  closeDoorWithHoldoff(EMERGENCY_HOLDOFF_MS);

  if (mqttClient.connected()) {
    mqttClient.publish(TOPIC_EMERGENCY, "RESET", true);
  }

  Serial.println("Emergency mode reset. Gate returned to CLOSED.");
}
