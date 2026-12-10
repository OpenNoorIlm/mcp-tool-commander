/**
 * 3D Model Viewer using Playwright + Three.js
 * 
 * Usage: node viewer_3d.js [model_path] [pinned] [width] [height] [x] [y]
 * 
 * Communication: stdin/stdout JSON messages for MCP integration.
 * - Receives: load_model, set_camera, set_model_transform, set_render_settings, capture, close_window
 * - Sends: model_loaded, screenshot, window_config, close_window
 */

import { chromium } from 'playwright';
import express from 'express';
import { WebSocketServer } from 'ws';
import { createServer } from 'http';
import { readFileSync } from 'fs';
import { fileURLToPath } from 'url';
import { dirname, join, basename, dirname as pathDirname, resolve } from 'path';

const __filename = fileURLToPath(import.meta.url);
const __dirname = dirname(__filename);

const WINDOW_WIDTH = 1280;
const WINDOW_HEIGHT = 800;

class Viewer3D {
    constructor(options = {}) {
        this.modelPath = options.modelPath || null;
        this.pinned = options.pinned !== false;
        this.width = options.width || WINDOW_WIDTH;
        this.height = options.height || WINDOW_HEIGHT;
        this.browser = null;
        this.page = null;
        this.wsServer = null;
        this.wsClient = null;
        this.messageId = 0;
        this.pendingMessages = new Map();
        this.isRunning = false;
        this.httpServer = null;
        this.modelHttpServer = null;
    }

    async start() {
        console.error('[Viewer3D] Starting...', { modelPath: this.modelPath, pinned: this.pinned });
        
        // Set up HTTP server for model serving and HTML if needed
        if (this.modelPath) {
            console.error('[Viewer3D] Setting up model HTTP server...');
            await this.setupModelHttpServer();
            console.error('[Viewer3D] Model HTTP server setup complete, port:', this.modelHttpPort);
        }
        
        // Set up WebSocket server for communication
        console.error('[Viewer3D] Setting up WebSocket server...');
        await this.setupWebSocketServer();
        console.error('[Viewer3D] WebSocket server setup complete, port:', this.wsPort);

        // Launch browser
        this.browser = await chromium.launch({
            headless: false,
            args: [
                '--no-sandbox',
                '--disable-setuid-sandbox',
                '--disable-dev-shm-usage',
                '--disable-gpu',
                `--window-size=${this.width},${this.height}`,
            ]
        });

        // Create context with permissions
        const context = await this.browser.newContext({
            viewport: { width: this.width, height: this.height },
            permissions: ['clipboard-read', 'clipboard-write'],
        });

        this.page = await context.newPage();
        
        // Enable console logging
        this.page.on('console', msg => {
            const text = msg.text();
            if (!text.includes('[Viewer3D]')) {
                console.error('[Browser Console]', text);
            }
        });

        this.page.on('pageerror', error => {
            console.error('[Browser Error]', error.message);
        });

        // Determine the URL to load
        let url;
        if (this.modelPath) {
            // Serve HTML from our HTTP server
            url = `http://localhost:${this.modelHttpPort}/viewer_3d.html?model=${encodeURIComponent(`http://localhost:${this.modelHttpPort}/${basename(this.modelPath)}`)}`;
        } else {
            url = `http://localhost:${this.modelHttpPort}/viewer_3d.html`;
        }

        await this.page.goto(url, { waitUntil: 'domcontentloaded' });
        
        // Wait for init
        await this.page.waitForFunction(() => window.viewerApp?.isReady === true, { timeout: 10000 });
        
        this.isRunning = true;
        console.error('[Viewer3D] Ready');

        // Send initial state request
        this.sendToServer({ type: 'get_state', payload: {} });

        // Handle process termination
        process.on('SIGINT', () => this.shutdown());
        process.on('SIGTERM', () => this.shutdown());
        process.on('exit', () => this.shutdown());

        // Read stdin for messages from server
        this.setupStdin();

        // Keep process alive
        await new Promise(() => {});
    }

    async setupModelHttpServer() {
        console.error('[Viewer3D] Entering setupModelHttpServer...');
        return new Promise((resolve, reject) => {
            console.error('[Viewer3D] Promise created, setting up server...');
            const app = express();
            const modelDir = dirname(this.modelPath);
            const modelFile = basename(this.modelPath);
            const viewerDir = __dirname;
            
            // CORS middleware must come FIRST
            app.use((req, res, next) => {
                res.header('Access-Control-Allow-Origin', '*');
                res.header('Access-Control-Allow-Methods', 'GET, OPTIONS');
                res.header('Access-Control-Allow-Headers', 'Content-Type');
                next();
            });
            
            app.options('*', (req, res) => {
                res.header('Access-Control-Allow-Origin', '*');
                res.header('Access-Control-Allow-Methods', 'GET, OPTIONS');
                res.header('Access-Control-Allow-Headers', 'Content-Type');
                res.sendStatus(200);
            });
            
            // Serve viewer_3d.html
            app.get('/viewer_3d.html', (req, res) => {
                res.setHeader('Content-Type', 'text/html');
                let html = readFileSync(join(__dirname, 'viewer_3d.html'), 'utf-8');
                // Inject WebSocket port
                html = html.replace('window.__TODO_WS_PORT__', String(this.wsPort));
                res.send(html);
            });
            
            // Add request logging
            app.use((req, res, next) => {
                console.error(`[Viewer3D] HTTP ${req.method} ${req.url}`);
                next();
            });
            
            // Add request logging for static files
            app.use((req, res, next) => {
                console.error(`[Viewer3D] Static HTTP ${req.method} ${req.url}`);
                next();
            });
            
            // Then static files (model files)
            const staticDir = dirname(resolve(this.modelPath));
            console.error(`[Viewer3D] Static files served from: ${staticDir}`);
            app.use(express.static(staticDir));
            
            this.modelHttpServer = createServer(app);
            console.error('[Viewer3D] Server created, attaching listeners...');
            
            // Attach error handler FIRST
            this.modelHttpServer.on('error', (e) => {
                console.error('[Viewer3D] Server error:', e);
                reject(e);
            });
            
            this.modelHttpServer.once('listening', () => {
                console.error('[Viewer3D] Listening event fired!');
                try {
                    this.modelHttpPort = this.modelHttpServer.address().port;
                    console.error('[Viewer3D] Model HTTP server started on port', this.modelHttpPort);
                    resolve();
                } catch (e) {
                    console.error('[Viewer3D] Error getting port:', e);
                    resolve();
                }
            });
            
            // Check if already listening (unlikely but possible)
            if (this.modelHttpServer.listening) {
                console.error('[Viewer3D] Server already listening!');
                try {
                    this.modelHttpPort = this.modelHttpServer.address().port;
                    resolve();
                } catch (e) {
                    resolve();
                }
            }
            
            console.error('[Viewer3D] Calling listen(0)...');
            this.modelHttpServer.listen(0, () => {
                console.error('[Viewer3D] Listen callback fired!');
                try {
                    this.modelHttpPort = this.modelHttpServer.address().port;
                    console.error('[Viewer3D] Model HTTP server started on port (callback)', this.modelHttpPort);
                    resolve();
                } catch (e) {
                    console.error('[Viewer3D] Error getting port:', e);
                    resolve();
                }
            });
            console.error('[Viewer3D] listen() returned');
            
            // Also check server address immediately
            console.error('[Viewer3D] Checking server.address() immediately:', this.modelHttpServer.address());
            
            // Fallback timeout
            setTimeout(() => {
                if (this.modelHttpServer.listening && !this.modelHttpPort) {
                    console.error('[Viewer3D] Timeout: server listening but no port set!');
                    try {
                        this.modelHttpPort = this.modelHttpServer.address().port;
                        resolve();
                    } catch (e) {
                        resolve();
                    }
                } else if (!this.modelHttpServer.listening) {
                    console.error('[Viewer3D] ERROR: Server NOT listening after 200ms!');
                    reject(new Error('Server failed to start listening'));
                }
            }, 200);
        });
    }

    async setupWebSocketServer() {
        return new Promise((resolve) => {
            const app = express();
            const server = createServer(app);
            
            this.wsServer = new WebSocketServer({ server });
            
            this.wsServer.on('connection', (ws) => {
                console.error('[Viewer3D] WebSocket client connected');
                this.wsClient = ws;

                ws.on('message', (data) => {
                    try {
                        const msg = JSON.parse(data.toString());
                        this.handleClientMessage(msg);
                    } catch (e) {
                        console.error('[Viewer3D] WS parse error:', e);
                    }
                });

                ws.on('close', () => {
                    console.error('[Viewer3D] WebSocket client disconnected');
                    this.wsClient = null;
                });
            });

            server.listen(0, () => {
                this.wsPort = server.address().port;
                console.error('[Viewer3D] WebSocket server started on port', this.wsPort);
                resolve();
            });
        });
    }

    setupStdin() {
        const readline = require('readline');
        const rl = readline.createInterface({
            input: process.stdin,
            output: process.stdout,
            terminal: false
        });

        rl.on('line', (line) => {
            line = line.trim();
            if (!line) return;
            try {
                const msg = JSON.parse(line);
                this.handleServerMessage(msg);
            } catch (e) {
                console.error('[Viewer3D] Stdin parse error:', e, 'line:', line);
            }
        });

        rl.on('close', () => {
            console.error('[Viewer3D] Stdin closed');
            this.shutdown();
        });
    }

    sendToServer(message) {
        const id = ++this.messageId;
        const msg = { id, ...message };
        
        return new Promise((resolve, reject) => {
            this.pendingMessages.set(id, { resolve, reject, timeout: setTimeout(() => {
                this.pendingMessages.delete(id);
                reject(new Error('Message timeout'));
            }, 10000) });
            
            process.stdout.write(JSON.stringify(msg) + '\n');
        });
    }

    sendToClient(message) {
        if (this.wsClient && this.wsClient.readyState === 1) {
            this.wsClient.send(JSON.stringify(message));
        }
    }

    handleServerMessage(msg) {
        // Messages from server via stdin
        this.sendToClient(msg);
    }

    handleClientMessage(msg) {
        // Messages from browser via WebSocket
        if (msg.id && this.pendingMessages.has(msg.id)) {
            const pending = this.pendingMessages.get(msg.id);
            clearTimeout(pending.timeout);
            this.pendingMessages.delete(msg.id);
            if (msg.error) {
                pending.reject(new Error(msg.error));
            } else {
                pending.resolve(msg.result);
            }
        } else if (msg.type === 'action') {
            // Forward actions to server
            process.stdout.write(JSON.stringify(msg) + '\n');
        } else if (msg.type === 'log') {
            console.error('[Browser]', msg.message);
        }
    }

    async shutdown() {
        if (!this.isRunning) return;
        this.isRunning = false;
        console.error('[Viewer3D] Shutting down...');
        
        if (this.page) await this.page.close().catch(() => {});
        if (this.browser) await this.browser.close().catch(() => {});
        if (this.wsServer) this.wsServer.close();
        if (this.modelHttpServer) this.modelHttpServer.close();
        
        process.exit(0);
    }
}

// Parse command line arguments
const args = process.argv.slice(2);
const modelPath = args[0] || null;
const pinned = args[1] !== 'false';
const width = parseInt(args[2]) || WINDOW_WIDTH;
const height = parseInt(args[3]) || WINDOW_HEIGHT;

const viewer = new Viewer3D({ modelPath, pinned, width, height });
viewer.start().catch(err => {
    console.error('[Viewer3D] Fatal error:', err);
    process.exit(1);
});