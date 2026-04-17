/**
 * Jarvis Overlay - Electron main process.
 * Creates always-on-top floating window.
 * Manages WebSocket connection to Python backend.
 */

const { app, BrowserWindow, ipcMain, screen, globalShortcut } = require('electron');
const path = require('path');
const WebSocket = require('ws');

const WS_URL = 'ws://localhost:8765';
const RECONNECT_INTERVAL_MS = 3000;

let mainWindow = null;
let ws = null;
let wsReconnectTimer = null;
let isConnected = false;

// ── Window creation ──────────────────────────────────────────────────────────

function createWindow() {
  const { width: screenWidth, height: screenHeight } = screen.getPrimaryDisplay().workAreaSize;

  const WIN_WIDTH = 380;
  const WIN_HEIGHT = 520;

  mainWindow = new BrowserWindow({
    width: WIN_WIDTH,
    height: WIN_HEIGHT,
    x: screenWidth - WIN_WIDTH - 20,
    y: screenHeight - WIN_HEIGHT - 40,
    frame: false,
    transparent: true,
    alwaysOnTop: true,
    skipTaskbar: true,
    resizable: true,
    minWidth: 280,
    minHeight: 200,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  // Load React app (inline HTML with embedded JS for simplicity)
  mainWindow.loadFile(path.join(__dirname, '..', 'index.html'));

  // Keep always on top across all spaces
  mainWindow.setAlwaysOnTop(true, 'screen-saver');
  mainWindow.setVisibleOnAllWorkspaces(true);

  mainWindow.on('closed', () => {
    mainWindow = null;
  });

  // Open DevTools in dev mode
  if (process.argv.includes('--dev')) {
    mainWindow.webContents.openDevTools({ mode: 'detach' });
  }

  console.log('Jarvis overlay window created');
}

// ── WebSocket connection ─────────────────────────────────────────────────────

function connectWebSocket() {
  if (ws && ws.readyState === WebSocket.OPEN) return;

  try {
    ws = new WebSocket(WS_URL);

    ws.on('open', () => {
      isConnected = true;
      console.log('Connected to Jarvis backend');
      if (mainWindow) {
        mainWindow.webContents.send('ws:status', { connected: true });
      }
      // Request initial status
      ws.send(JSON.stringify({ type: 'get_status' }));
    });

    ws.on('message', (data) => {
      try {
        const msg = JSON.parse(data.toString());
        if (mainWindow && !mainWindow.isDestroyed()) {
          mainWindow.webContents.send('ws:message', msg);
        }
      } catch (e) {
        console.error('WS parse error:', e);
      }
    });

    ws.on('close', () => {
      isConnected = false;
      console.log('Backend disconnected - reconnecting...');
      if (mainWindow) {
        mainWindow.webContents.send('ws:status', { connected: false });
      }
      scheduleReconnect();
    });

    ws.on('error', (err) => {
      // Suppress connection refused noise
      if (err.code !== 'ECONNREFUSED') {
        console.error('WebSocket error:', err.message);
      }
    });

  } catch (e) {
    console.error('WebSocket creation error:', e);
    scheduleReconnect();
  }
}

function scheduleReconnect() {
  if (wsReconnectTimer) clearTimeout(wsReconnectTimer);
  wsReconnectTimer = setTimeout(connectWebSocket, RECONNECT_INTERVAL_MS);
}

// ── IPC handlers ─────────────────────────────────────────────────────────────

ipcMain.on('ws:send', (event, data) => {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(data));
  }
});

ipcMain.on('window:minimize', () => {
  if (mainWindow) mainWindow.minimize();
});

ipcMain.on('window:close', () => {
  app.quit();
});

ipcMain.on('window:toggle', () => {
  if (!mainWindow) return;
  if (mainWindow.isVisible()) {
    mainWindow.hide();
  } else {
    mainWindow.show();
    mainWindow.focus();
  }
});

// ── Global shortcuts ─────────────────────────────────────────────────────────

function registerGlobalShortcuts() {
  const shortcuts = {
    'Alt+J': 'overlay_toggle',
    'Alt+V': 'vision_toggle',
    'Alt+P': 'pause_toggle',
    'Alt+G': 'game_mode',
    'Alt+N': 'save_notes',
    'Alt+H': 'highlight_manual',
  };

  for (const [combo, action] of Object.entries(shortcuts)) {
    try {
      globalShortcut.register(combo, () => {
        if (action === 'overlay_toggle') {
          ipcMain.emit('window:toggle');
        }
        // Forward other hotkeys to backend
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: 'hotkey', action }));
        }
        if (mainWindow && !mainWindow.isDestroyed()) {
          mainWindow.webContents.send('ws:message', {
            type: `hotkey.${action}`
          });
        }
      });
    } catch (e) {
      console.warn(`Could not register shortcut ${combo}:`, e.message);
    }
  }
}

// ── App lifecycle ─────────────────────────────────────────────────────────────

app.whenReady().then(() => {
  // WebSocket requires this module - handle missing gracefully
  try {
    require('ws');
  } catch (e) {
    console.error('ws module not found - run: npm install');
    // Still create window, just without backend connection
  }

  createWindow();
  registerGlobalShortcuts();
  connectWebSocket();

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on('window-all-closed', () => {
  globalShortcut.unregisterAll();
  if (ws) ws.close();
  if (process.platform !== 'darwin') app.quit();
});

app.on('will-quit', () => {
  globalShortcut.unregisterAll();
  if (ws) ws.close();
});
