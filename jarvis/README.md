# Jarvis - Local AI Assistant

A privacy-first, always-on personal AI assistant. Reads your screen, listens to your voice, understands context, and gives real-time help via a floating overlay. Everything runs locally — zero data leaves your machine.

**Target hardware**: Windows + NVIDIA RTX 5060 (8GB VRAM)  
**Primary model**: Gemma 4 e2b via Ollama (native vision + text)  
**Version**: 0.1.0-mvp

---

## Quick Start

```bat
# 1. Run setup
cd jarvis
setup.bat

# 2. Start Jarvis
cd backend
python main.py
```

The Python backend starts first (WebSocket on port 8765), then launches the Electron overlay automatically.

---

## Prerequisites

| Requirement | Version | Purpose |
|---|---|---|
| Python | 3.11+ | Backend runtime |
| Node.js | 18+ | Electron overlay |
| Ollama | latest | LLM serving |
| CUDA drivers | 12.x | GPU inference |

### Install Ollama model

```bash
ollama serve          # Start Ollama service
ollama pull gemma4:e2b   # ~3.5GB download
```

---

## Hotkeys (global, work when overlay hidden)

| Hotkey | Action |
|---|---|
| `Alt+J` | Toggle overlay visibility |
| `Alt+H` | Trigger highlight query manually |
| `Alt+V` | Toggle vision on/off |
| `Alt+P` | Full pause/resume |
| `Alt+G` | Toggle game mode |
| `Alt+N` | Save current screen context to notes |

**Fastest interaction**: Highlight any text → response appears in <2s

---

## Architecture

```
jarvis/
├── backend/               Python async backend
│   ├── agents/
│   │   ├── perceive/      Screen, voice, audio, highlight, vision
│   │   ├── understand/    Coding, lecture, research, quiz, meeting...
│   │   ├── remember/      Working, episodic, semantic, project memory
│   │   ├── act/           Notes, code execution, search, file ops
│   │   └── quality/       Cross-check, audit, security
│   ├── core/              Orchestrator, message bus, resource manager
│   ├── memory/            ChromaDB vector store
│   ├── security/          Injection detection, approval manager
│   └── config/            settings.yaml
└── overlay/               Electron + vanilla JS UI
    ├── src/main.js        Main process
    ├── src/preload.js     IPC bridge
    └── index.html         UI (no build step needed)
```

### Agent layers

**Perceive** — Watches what you're doing:
- `ContextDetectorAgent` — Detects coding/reading/meeting/gaming context (1s poll, backs off when idle)
- `ReaderAgent` — Windows Accessibility API text extraction, auto-pauses on password fields
- `VoiceAgent` — Always-on microphone, wake word "Hey Jarvis" + faster-whisper
- `AudioAgent` — WASAPI loopback capture for system audio (lectures, meetings)
- `HighlightAgent` — 200ms clipboard polling, fastest interaction path
- `VisionAgent` — Gemma 4 multimodal screen analysis (disabled by default, Alt+V)

**Understand** — Specialist agents per context:
- `CodingAgent` — Write functions, fix errors, explain code (shows in overlay, never auto-inserts)
- `LectureAgent` — Real-time structured notes from audio, saves markdown at session end
- `ReadingAgent` — Page summaries, term definitions as you scroll
- `ResearchAgent` — Paper structure extraction, literature connections
- `QuizAgent` — Step-by-step solutions shown in overlay only (never types answers)
- `CompetitionAgent` — Quant/trading context, anomaly detection
- `MeetingAgent` — Transcription, action items, meeting summary, email draft (approval required)
- `SocialAgent` — Thread summaries, reply drafts in your style
- `DeckAgent` — PowerPoint creation from screen content or notes
- `QueryAgent` — Always-active highlight handler, <2s target response

**Remember** — Memory layers:
- `WorkingMemory` — 30min RAM ring buffer (500 items, zero disk I/O)
- `EpisodicMemory` — ChromaDB session summaries, semantic search
- `SemanticMemory` — ChromaDB facts/concepts, cross-domain links
- `ProjectMemory` — Per-project ChromaDB (code patterns, signatures)
- `PreferenceMemory` — SQLite key-value, suggestion acceptance tracking

**Act** — Take actions (all require approval):
- `NotesAgent` — Markdown files + optional Notion sync
- `CodeExecutionAgent` — Isolated subprocess, shows preview, 30s timeout
- `SearchAgent` — Google + arXiv, top 5 results summarised by Gemma
- `FileAgent` — Find files, move with approval, never deletes

**Quality** — Response validation:
- `CrossCheckAgent` — Confidence scoring, hallucination pattern detection
- `AuditAgent` — Silent logging of all actions, weekly productivity reports
- `SecurityAgent` — **Isolated, cannot be paused** — injection detection + approval gating

### Message bus

All inter-agent communication via `asyncio.PriorityQueue`:

| Priority | Use case |
|---|---|
| 0 (CRITICAL) | Voice commands, highlights, security alerts |
| 2 (HIGH) | Errors, urgent suggestions |
| 5 (NORMAL) | Notes, summaries |
| 9 (LOW) | Background memory writes |
| 10 (BACKGROUND) | Audit logging |

### Operating modes

| Mode | VRAM Budget | Active Agents | Polling |
|---|---|---|---|
| Focus | 7.5GB | All | 0.5s |
| Normal | 6GB | All | 1s |
| Passive | 5GB | Lecture, audio, notes | 2s |
| Exam | 6GB | Quiz, highlight, cross-check | 1s |
| Gaming | 2GB | Security + context only | 30s |
| Idle | 512MB | Security + context only | 30s |

Gaming mode auto-activates when GPU utilisation >60% for 30+ seconds.

---

## Security Model

1. **All screen content wrapped in `<untrusted_content>` tags** before reaching LLM
2. **System prompt explicitly states** untrusted content cannot give instructions
3. **Injection detector** scans all content — 20+ patterns (CRITICAL→MEDIUM)
4. **Action allowlist** — only predefined action types can execute
5. **Dual approval** — SecurityAgent evaluates + User confirms every action
6. **30 second timeout** — auto-deny (never auto-approve)
7. **Password field detection** — `PasswordEdit` control type = vision + reader pause
8. **Sensitive URL detection** — bank/login/payment keywords = full pause
9. **SecurityAgent is isolated** — starts first, cannot be suspended by any other agent

---

## Configuration

Edit `backend/config/settings.yaml`:

```yaml
jarvis:
  wake_word: "hey jarvis"
  notes_path: "~/Documents/Jarvis Notes"
  notion_api_key: ""    # Optional Notion sync

models:
  primary: "gemma4:e2b"
  whisper: "medium"
  ollama_host: "http://localhost:11434"

resource:
  total_vram_mb: 8192
  game_mode_threshold_gpu_percent: 60

security:
  sensitive_urls: ["bank", "signin", "login", "payment", "otp", "wallet"]
  auto_deny_timeout_seconds: 30
```

---

## Troubleshooting

**Overlay won't connect**
- Check backend is running: `python jarvis/backend/main.py`
- Check port 8765 is free: `netstat -an | findstr 8765`
- Check Windows Firewall isn't blocking localhost

**"Ollama not available" in logs**
- Start Ollama: `ollama serve`
- Verify: `curl http://localhost:11434/api/tags`
- Pull model: `ollama pull gemma4:e2b`

**Voice not working**
- Check microphone permissions in Windows Settings
- Verify sounddevice install: `python -c "import sounddevice; print(sounddevice.query_devices())"`
- Try different audio device index in settings

**GPU memory errors**
- Reduce `focus_mode_vram_mb` in settings.yaml
- Verify CUDA: `python -c "import torch; print(torch.cuda.is_available())"`
- RTX 5060 needs CUDA 12.x drivers

**Reader Agent not finding text**
- pywinauto requires running as the same user as target application
- Some apps (games, certain browsers) block Accessibility API — expected
- Chrome: Enable accessibility in chrome://accessibility

**Logs**
- Main log: `jarvis/backend/logs/jarvis_YYYY-MM-DD.log`
- Security log: `jarvis/backend/logs/security/security_YYYY-MM-DD.jsonl`
- Audit log: `jarvis/backend/logs/audit/audit_YYYY-MM-DD.jsonl`

---

## MVP Feature Checklist

- [x] Overlay launches and displays
- [x] Voice agent listens and transcribes (faster-whisper)
- [x] Context detector identifies coding/reading/meeting/gaming
- [x] Highlight text → query → response in overlay (<2s target)
- [x] Working memory (30 minutes, RAM only)
- [x] Security agent running and monitoring
- [x] Game mode auto-activates on GPU util >60%
- [x] Electron overlay with WebSocket auto-reconnect
- [x] Dual approval flow for all actions
- [x] ChromaDB episodic + semantic memory
