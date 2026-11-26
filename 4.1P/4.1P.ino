#include <SPI.h>
#include <MFRC522.h>
#include <WiFiNINA.h>
#include <PubSubClient.h>
#include <Servo.h>

// --- Network & MQTT Settings ---
char ssid[] = "Shruti";       // Hotspot Name
char pass[] = "shruti04";     // Hotspot Password

const char* mqtt_server   = "10.113.144.144";
const char* scan_topic    = "library/rfid/scan";
const char* door_topic    = "library/door/control";
const char* timeout_topic = "library/door/timeout";

// --- Hardware Pin Definitions ---
#define SS_PIN     10
#define RST_PIN    9

#define SERVO_PIN  3
#define IR_PIN     4
#define BUZZER_PIN 5

// Change to LOW if sensor outputs LOW when beam is broken
#define IR_TRIGGER_STATE HIGH

// --- Global Objects & Variables ---
MFRC522 rfidReader(SS_PIN, RST_PIN);
WiFiClient wifiClient;
PubSubClient mqttClient(wifiClient);
Servo doorServo;

bool isDoorOpen = false;
String lastScannedUID = "";
unsigned long lastScanTime = 0;

// --- Helper Functions ---

void playTailgateAlarm() {
  digitalWrite(BUZZER_PIN, HIGH); delay(100); digitalWrite(BUZZER_PIN, LOW); delay(100);
  digitalWrite(BUZZER_PIN, HIGH); delay(100); digitalWrite(BUZZER_PIN, LOW);
}

// Debounce helper to filter IR sensor noise (must be broken continuously for >80ms)
bool isIRBeamBroken() {
  if (digitalRead(IR_PIN) == IR_TRIGGER_STATE) {
    delay(80); // Noise filter debounce
    return (digitalRead(IR_PIN) == IR_TRIGGER_STATE);
  }
  return false;
}

// Handle passage after UNLOCK signal is received from Pi
void executeDoorPassageSequence() {
  isDoorOpen = true;
  Serial.println("[GATE UNLOCKED] Opening barrier to 90 degrees...");
  doorServo.write(90);
  
  unsigned long windowStart = millis();
  bool personPassed = false;
  
  // 5-Second passage window
  while (millis() - windowStart < 5000) {
    mqttClient.loop();
    
    if (isIRBeamBroken()) {
      Serial.println("[IR SENSOR] Person entering barrier...");
      personPassed = true;
      
      unsigned long beamBreakStart = millis();
      bool obstructionAlerting = false;
      
      // Wait until person clears the beam (or alarm if standing > 7s)
      while (isIRBeamBroken()) {
        if (millis() - beamBreakStart > 7000) {
          Serial.println("[OBSTRUCTION ALARM] Doorway blocked > 7 seconds!");
          digitalWrite(BUZZER_PIN, HIGH); delay(150);
          digitalWrite(BUZZER_PIN, LOW);  delay(150);
          obstructionAlerting = true;
        }
        delay(50);
      }
      
      if (obstructionAlerting) {
        digitalWrite(BUZZER_PIN, LOW);
      }
      
      Serial.println("[IR SENSOR] Beam cleared. Checking for tailgater...");
      delay(200); // Short grace window to check if a second person follows
      
      // Check if a second person immediately breaks the beam
      if (isIRBeamBroken()) {
        Serial.println("[TAILGATING BREACH] Second person detected!");
        playTailgateAlarm();
      }
      
      break; // Exit passage loop to close door immediately behind 1st person
    }
    delay(20);
  }

  // Handle Walk-Away Timeout if nobody entered
  if (!personPassed) {
    Serial.println("[TIMEOUT] 5s elapsed with no passage. Closing door silently.");
    mqttClient.publish(timeout_topic, lastScannedUID.c_str());
  } else {
    Serial.println("[SUCCESS] Passage complete. Closing barrier.");
  }

  doorServo.write(0); // Close barrier
  delay(500);
  isDoorOpen = false;
}

void mqttCallback(char* topic, byte* payload, unsigned int length) {
  String message = "";
  for (unsigned int i = 0; i < length; i++) {
    message += (char)payload[i];
  }
  
  Serial.print("\n[MQTT RECEIVED] Command: ");
  Serial.println(message);

  if (message == "UNLOCK") {
    executeDoorPassageSequence();
  } else if (message == "DENIED") {
    // SILENT DENIAL: No beeps, door stays locked at 0 degrees
    Serial.println("[ACCESS DENIED] Silent refusal. Door remains locked.");
  }
}

void setup() {
  Serial.begin(9600);
  
  // Force buzzer LOW as first line of execution
  pinMode(BUZZER_PIN, OUTPUT);
  digitalWrite(BUZZER_PIN, LOW);
  
  pinMode(RST_PIN, OUTPUT);
  digitalWrite(RST_PIN, HIGH);
  
  pinMode(IR_PIN, INPUT_PULLUP);

  doorServo.attach(SERVO_PIN);
  doorServo.write(0); // Ensure door starts closed
  isDoorOpen = false;

  SPI.begin();
  rfidReader.PCD_Init();
  
  connectToWiFi();
  mqttClient.setServer(mqtt_server, 1883);
  mqttClient.setCallback(mqttCallback);
  
  Serial.println("\n[SYSTEM BOOT] Waiting 2s for IR sensor to stabilize...");
  delay(2000); // Warm-up buffer
  
  Serial.println("[SYSTEM READY] IoT Anti-Tailgating Barrier Active.");
}

void loop() {
  if (!mqttClient.connected()) {
    reconnectMQTT();
  }
  mqttClient.loop();

  digitalWrite(RST_PIN, HIGH);

  // Check for unauthorized breach when door is CLOSED
  if (!isDoorOpen && isIRBeamBroken()) {
    Serial.println("[SECURITY ALARM] Unauthorized breach detected!");
    digitalWrite(BUZZER_PIN, HIGH);
    delay(100);
    digitalWrite(BUZZER_PIN, LOW);
    delay(150);
  }

  // Scan RFID Card
  if (rfidReader.PICC_IsNewCardPresent() && rfidReader.PICC_ReadCardSerial()) {
    String scannedUID = formatUID(rfidReader.uid.uidByte, rfidReader.uid.size);
    
    // 3-Second cooldown debounce per UID
    if (scannedUID != lastScannedUID || (millis() - lastScanTime > 3000)) {
      lastScannedUID = scannedUID;
      lastScanTime = millis();
      
      Serial.print("\n[CARD SCANNED] UID: ");
      Serial.println(scannedUID);

      // Publish scan payload to Pi server
      mqttClient.publish(scan_topic, scannedUID.c_str());
    }

    rfidReader.PICC_HaltA();
    rfidReader.PCD_StopCrypto1();
  }
}

void connectToWiFi() {
  Serial.print("Connecting to Wi-Fi: ");
  Serial.println(ssid);
  while (WiFi.begin(ssid, pass) != WL_CONNECTED) {
    delay(1000);
    Serial.print(".");
  }
  Serial.println("\n[Wi-Fi CONNECTED] Local IP: ");
  Serial.println(WiFi.localIP());
}

void reconnectMQTT() {
  while (!mqttClient.connected()) {
    Serial.print("Connecting to MQTT Broker...");
    if (mqttClient.connect("Nano33IoT_BarrierNode")) {
      Serial.println(" Connected!");
      mqttClient.subscribe(door_topic);
    } else {
      Serial.print(" Failed (rc=");
      Serial.print(mqttClient.state());
      Serial.println("). Retrying in 2s...");
      delay(2000);
    }
  }
}

String formatUID(byte *buffer, byte bufferSize) {
  String uidStr = "";
  for (byte i = 0; i < bufferSize; i++) {
    if (buffer[i] < 0x10) uidStr += "0";
    uidStr += String(buffer[i], HEX);
    if (i < bufferSize - 1) uidStr += " ";
  }
  uidStr.toUpperCase();
  return uidStr;
}