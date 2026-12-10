/**
 * Todo/Goal Window for MCP Tool Commander using Playwright
 * 
 * Communication: stdin/stdout JSON messages for MCP integration
 * - Receives: state_update, goal_update, todo_update, window_config, delete_goal, delete_todo
 * - Sends: action messages (create_goal, update_goal, delete_goal, create_todo, update_todo, delete_todo, reorder, poll, get_state, window_config, close_window)
 */

const { chromium } = require('playwright');
const { WebSocketServer } = require('ws');
const readline = require('readline');
const fs = require('fs');
const path = require('path');

const WINDOW_WIDTH = 1200;
const WINDOW_HEIGHT = 800;

class TodoGoalWindow {
    constructor(options = {}) {
        this.goalId = options.goalId || null;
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
    }

    async start() {
        console.error('[TodoWindow] Starting...', { goalId: this.goalId, pinned: this.pinned });
        
        // Load HTML from file
        const htmlPath = path.join(__dirname, 'todo_window.html');
        const html = fs.readFileSync(htmlPath, 'utf-8');
        console.error('[TodoWindow] HTML loaded from file');
        
        // Launch browser
        this.browser = await chromium.launch({
            headless: false,
            args: [
                '--no-sandbox',
                '--disable-setuid-sandbox',
                '--disable-dev-shm-usage',
                '--disable-gpu',
                '--window-size=' + this.width + ',' + this.height,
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
            if (text.startsWith('[WS]') || text.startsWith('[handleServerMessage]') || text.startsWith('[TodoWindow]')) {
                console.error(text);
            }
        });

        this.page.on('pageerror', error => {
            console.error('[Browser Error]', error.message);
        });

        // Set up WebSocket server for communication
        await this.setupWebSocket();

        // Inject WebSocket port into HTML
        const htmlWithPort = html.replace('window.__TODO_WS_PORT__', String(this.wsServer.address().port));

        // Load the HTML
        await this.page.setContent(htmlWithPort, { waitUntil: 'domcontentloaded' });
        
        // Wait for init
        await this.page.waitForFunction(() => window.todoApp?.isReady === true, { timeout: 10000 });
        
        this.isRunning = true;
        console.error('[TodoWindow] Ready');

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

    async setupWebSocket() {
        this.wsServer = new WebSocketServer({ port: 0 });
        const port = this.wsServer.address().port;
        console.error('[TodoWindow] WebSocket server on port', port);

        this.wsServer.on('connection', (ws) => {
            console.error('[TodoWindow] WebSocket client connected');
            this.wsClient = ws;

            ws.on('message', (data) => {
                try {
                    const msg = JSON.parse(data.toString());
                    this.handleClientMessage(msg);
                } catch (e) {
                    console.error('[TodoWindow] WS parse error:', e);
                }
            });

            ws.on('close', () => {
                console.error('[TodoWindow] WebSocket client disconnected');
                this.wsClient = null;
            });
        });
    }

    setupStdin() {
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
                console.error('[TodoWindow] Stdin parse error:', e, 'line:', line);
            }
        });

        rl.on('close', () => {
            console.error('[TodoWindow] Stdin closed');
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
        console.error('[TodoWindow] Shutting down...');
        
        if (this.page) await this.page.close().catch(() => {});
        if (this.browser) await this.browser.close().catch(() => {});
        if (this.wsServer) this.wsServer.close();
        
        process.exit(0);
    }
}

// Parse command line arguments
const args = process.argv.slice(2);
const goalId = args[0] || null;
const pinned = args[1] !== 'false';
const width = parseInt(args[2]) || WINDOW_WIDTH;
const height = parseInt(args[3]) || WINDOW_HEIGHT;

const window = new TodoGoalWindow({ goalId, pinned, width, height });
window.start().catch(err => {
    console.error('[TodoWindow] Fatal error:', err);
    process.exit(1);
});