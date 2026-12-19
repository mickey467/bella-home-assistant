# Bella — Voice-Controlled Home Appliances Assistant

> Talk to your house. Bella listens through your microphone, understands you with an LLM agent, and switches real appliances over Bluetooth through a **TM4C123GH6PM** microcontroller. Then it tells you what it did, out loud.

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![C](https://img.shields.io/badge/Firmware-C%20(bare--metal)-A8B9CC?logo=c&logoColor=white)
![PySide6](https://img.shields.io/badge/GUI-PySide6-41CD52?logo=qt&logoColor=white)
![Tests](https://img.shields.io/badge/tests-42%20passing-brightgreen)
![License](https://img.shields.io/badge/license-MIT-blue)

<!-- Add a screenshot or demo GIF here, e.g.:
![Bella desktop app](docs/screenshot.png)
-->

**Course project:** CSE322 / CSE411s, Embedded Systems.

---

## What it does

> "Bella, turn on the lamp."  *→ relay clicks →* "Done, the lamp is on."
>
> "Is the door open?"  *→ reads reed switch →* "No, the door is closed."
>
> "Set the temperature alarm to 28 degrees."  *→ firmware raises an alarm above 28 °C*

| Capability | Hardware |
|---|---|
| Turn lamp on / off | Relay on PA2 (active-low) |
| Turn power plug on / off | Relay on PA3 (active-low) |
| Read room temperature | LM35 on PE3 / AIN0 |
| Door open / closed | Magnetic reed switch on PA4 |
| Over-temperature alarm with a configurable limit | Evaluated on the MCU, pushed to the PC |
| Full home status, "turn off everything" | Combined tools |

## Highlights

- **Fully local speech pipeline.** Speech-to-text runs on [Faster-Whisper](https://github.com/SYSTRAN/faster-whisper) (`small`, int8, CPU) and text-to-speech runs on [Piper](https://github.com/rhasspy/piper). No audio leaves the machine; only the transcript goes to the LLM.
- **Tool-calling LLM agent, kept honest.** The agent (any tool-capable model via OpenRouter) can only act through 11 typed, **Pydantic-validated** tools. It may only say an appliance changed state after the microcontroller sends back an **ACK**, so it never claims success that didn't happen.
- **Bare-metal firmware.** Register-level C for the TM4C123 with no TivaWare driver library: GPIO, UART1, ADC0 and a polled SysTick for timing.
- **Simple, robust wire protocol.** Newline-terminated ASCII over HC-05 Bluetooth SPP at 9600 baud, with input validation on both sides, ACK timeouts and auto-reconnect.
- **Runs without hardware.** A `MockSerialPort` emulates the board (relays, door, temperature, alarm), so you can try the whole app with `--mock`.
- **Three front-ends, one core:** a PySide6 desktop app, a voice CLI and a text CLI.
- **Tested.** 42 pytest tests cover the protocol parser, state manager, Bluetooth service, tool validation, the agent loop (with a fake LLM) and the speech services.

## Architecture

```mermaid
flowchart LR
    Mic[🎤 Microphone] --> STT[Faster-Whisper<br/>local STT]
    STT --> Agent[Bella Agent<br/>LLM via OpenRouter]
    Agent -- tool calls --> Tools[11 validated tools<br/>Pydantic]
    Tools --> BT[BluetoothService<br/>PySerial 9600 baud]
    BT <-- "LAMP:1 / ACK:LAMP:1<br/>TEMP:24.5 / DOOR:OPEN" --> HC05[HC-05]
    HC05 <--> MCU[TM4C123GH6PM]
    MCU --> Relays[Lamp & Plug relays]
    Sensors[LM35 · Reed switch] --> MCU
    BT --> State[StateManager<br/>live home state]
    State --> Agent
    Agent -- reply text --> TTS[Piper<br/>local TTS]
    TTS --> Spk[🔊 Speakers]
    State --> UI[PySide6 GUI]
```

1. The microphone records audio, which **Faster-Whisper** turns into a transcript.
2. The **Bella agent** sends the transcript to the LLM together with the tool schemas.
3. The LLM picks tools. Their arguments are validated, then sent to `BluetoothService`, which writes a command and **waits for the ACK**.
4. The TM4C123 drives the relays, samples the sensors and streams telemetry back.
5. The agent answers **only from confirmed tool results**, and **Piper** speaks the reply.

## Serial protocol

| Direction | Message | Meaning |
|---|---|---|
| PC → MCU | `LAMP:1` / `LAMP:0` | Lamp relay on / off |
| PC → MCU | `PLUG:1` / `PLUG:0` | Plug relay on / off |
| PC → MCU | `LIMIT:<0-100>` | Set the temperature alarm threshold (°C) |
| PC → MCU | `STATUS?` | Request a full state dump |
| MCU → PC | `ACK:LAMP:<0/1>`, `ACK:PLUG:<0/1>`, `ACK:LIMIT:<n>` | Command confirmed |
| MCU → PC | `TEMP:<float>` | LM35 reading (°C) |
| MCU → PC | `DOOR:OPEN` / `DOOR:CLOSED` | Door state change |
| MCU → PC | `ALARM:1` / `ALARM:0` | Temperature above / below the limit |

All messages are ASCII and end with `\n`.

## Hardware wiring

| TM4C123 pin | Connected to |
|---|---|
| PA2 | Lamp relay IN (active-low) |
| PA3 | Plug relay IN (active-low) |
| PA4 | Reed switch (internal pull-up, other leg to GND) |
| PE3 (AIN0) | LM35 Vout (10 mV/°C) |
| PB0 (U1Rx) | HC-05 TXD |
| PB1 (U1Tx) | HC-05 RXD |

The firmware is in [`board_code/main.c`](board_code/main.c) and was built with IAR Embedded Workbench. It includes `tm4c123_regs.h`, a register-definitions header (as in TI's `tm4c123gh6pm.h`) that is not part of this repo.

## Project structure

```text
Bella/
├── main.py                  # Entry point: GUI, voice CLI and text CLI
├── config.py                # Settings loaded from .env
├── agent/
│   ├── bella_agent.py       # LLM tool-calling loop
│   ├── tools.py             # 11 Pydantic-validated hardware tools
│   └── prompts.py           # System prompt and safety rules
├── services/
│   ├── bluetooth_service.py # Serial I/O thread, ACK waiting, auto-reconnect
│   ├── state_manager.py     # Thread-safe live home state
│   ├── audio_service.py     # Microphone recording and playback
│   ├── stt_service.py       # Faster-Whisper wrapper
│   └── tts_service.py       # Piper wrapper
├── hardware/
│   ├── protocol.py          # Message formatting and parsing
│   └── mock_serial.py       # Simulated TM4C123 board
├── ui/                      # PySide6 desktop app
├── board_code/main.c        # TM4C123 firmware
└── tests/                   # pytest suite
```

## Getting started

### 1. Install

```powershell
git clone https://github.com/mickey467/bella-home-assistant.git
cd bella-home-assistant
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Configure

```powershell
Copy-Item .env.example .env
```

Then set these in `.env`:

- `OPENROUTER_API_KEY`: your [OpenRouter](https://openrouter.ai) key.
- `BLUETOOTH_PORT`: the HC-05's outgoing COM port (for example `COM5`). Leave it blank if you use `--mock`.

### 3. Download a Piper voice

Download `en_US-lessac-medium.onnx` and `en_US-lessac-medium.onnx.json` from the [Piper voices repo](https://huggingface.co/rhasspy/piper-voices/tree/main/en/en_US/lessac/medium) and put them in `assets/`. You can also point `PIPER_VOICE_PATH` at them.

### 4. Run

```powershell
# Desktop app with simulated hardware
python main.py --mock

# Desktop app with the real board
python main.py --port COM5

# Voice CLI (press Enter to talk)
python main.py --voice-cli --mock

# Text-only CLI
python main.py --cli --mock

# Check that the configured model supports tool calling
python main.py --verify-model
```

### 5. Test

```powershell
pytest -v
```

## Design decisions

- **Confirm before claiming.** LLMs tend to say "Done!" too eagerly. Every state-changing tool waits for the firmware's ACK and returns `confirmed: true/false`, and the system prompt forbids claiming a change without that confirmation.
- **Speech on-device, reasoning in the cloud.** Speech-to-text and text-to-speech are the privacy-sensitive, latency-sensitive parts, so they run locally. The cloud LLM handles intent and tool selection, and it can be swapped for any OpenRouter model with one setting.
- **Strict layering.** The UI and CLIs depend on the agent, the agent on tools, tools on `BluetoothService`, and that on the protocol. Each layer can be tested on its own, which is what makes the mock board and the fake-LLM tests possible.
- **Alarm logic on the MCU.** The temperature threshold is checked on the microcontroller, so the alarm still works if the PC disconnects.

## License

[MIT](LICENSE)
