/**
 * Preload script - exposes safe IPC bridge to renderer.
 * Runs in isolated context with access to Node/Electron APIs.
 */

const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('jarvis', {
  // Send messages to main process
  send: (channel, data) => {
    const allowedChannels = [
      'ws:send', 'window:minimize', 'window:close',
      'window:toggle', 'hotkey:triggered'
    ];
    if (allowedChannels.includes(channel)) {
      ipcRenderer.send(channel, data);
    }
  },

  // Receive messages from main process
  on: (channel, callback) => {
    const allowedChannels = [
      'ws:message', 'ws:status', 'overlay:notification'
    ];
    if (allowedChannels.includes(channel)) {
      ipcRenderer.on(channel, (event, ...args) => callback(...args));
    }
  },

  // Remove listeners
  removeAllListeners: (channel) => {
    ipcRenderer.removeAllListeners(channel);
  }
});
