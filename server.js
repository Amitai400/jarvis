/* Ship Squad multiplayer server.
   A small "room" relay: players join a room by its code, and every player's state ("presence")
   is passed on to the others in that room. The game itself runs on the players' devices –
   the player who opened the room (the host) runs the enemies and the score.
   It also serves the game website from the public folder.
   Start: npm install && npm start   (PORT can be set by the hosting service, default 8080) */
const http = require('http');
const fs = require('fs');
const path = require('path');
const { WebSocketServer } = require('ws');

const PORT = process.env.PORT || 8080;
const MAX_PER_ROOM = 6;          // 4 players + spare places for reconnects
const MAX_MSG = 8 * 1024;        // a player's state is at most ~4 KB
const MAX_RATE = 90;             // messages per second per player
const ROOM_RE = /^[a-z0-9][a-z0-9_.-]{0,47}$/;
const rooms = new Map();         // room name -> Map(peer -> client)

// The website itself (the game) is served from the "public" folder, so one service hosts both.
const PUBLIC = path.join(__dirname, 'public');
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.png': 'image/png',
  '.webmanifest': 'application/manifest+json', '.json': 'application/json', '.css': 'text/css', '.ico': 'image/x-icon', '.txt': 'text/plain' };
const server = http.createServer((req, res) => {
  let url;
  try { url = decodeURIComponent(new URL(req.url, 'http://x').pathname); } catch (e) { res.writeHead(400); res.end(); return; }
  // health check, so hosting services see the server is up
  if (url === '/health') { res.writeHead(200, { 'content-type': 'text/plain' }); res.end(`ok – ${rooms.size} rooms open\n`); return; }
  if (url.endsWith('/')) url += 'index.html';
  const file = path.join(PUBLIC, path.normalize(url));
  if (!file.startsWith(PUBLIC + path.sep) || !TYPES[path.extname(file)]) { res.writeHead(404); res.end('Not found'); return; }
  fs.readFile(file, (err, data) => {
    if (err) { res.writeHead(404); res.end('Not found'); return; }
    const fresh = /\.(html|js|webmanifest)$/.test(file);   // the game, config and service worker: always check for a new version
    res.writeHead(200, { 'content-type': TYPES[path.extname(file)], 'cache-control': fresh ? 'no-cache' : 'public, max-age=86400',
      'x-content-type-options': 'nosniff' });
    res.end(data);
  });
});
const wss = new WebSocketServer({ server, maxPayload: MAX_MSG });

const newId = () => Math.random().toString(36).slice(2, 10) + Math.random().toString(36).slice(2, 6);
const send = (ws, obj) => { if (ws.readyState === 1) ws.send(JSON.stringify(obj)); };

function leave(c) {
  if (!c.room) return;
  const r = rooms.get(c.room);
  if (r) {
    r.delete(c.peer);
    for (const o of r.values()) send(o.ws, { t: 'bye', peer: c.peer });
    if (!r.size) rooms.delete(c.room);
  }
  c.room = null;
}

wss.on('connection', ws => {
  const c = { ws, peer: newId(), room: null, presence: {}, alive: true, count: 0, since: Date.now() };
  ws.on('pong', () => { c.alive = true; });
  ws.on('message', raw => {
    // rate limit: drop messages past MAX_RATE per second
    const now = Date.now();
    if (now - c.since > 1000) { c.since = now; c.count = 0; }
    if (++c.count > MAX_RATE) return;
    let m;
    try { m = JSON.parse(raw); } catch (e) { return; }
    if (!m || typeof m !== 'object') return;
    if (m.t === 'join') {
      const name = String(m.room || '');
      if (!ROOM_RE.test(name)) return send(ws, { t: 'error', code: 'invalid_argument' });
      leave(c);
      let r = rooms.get(name);
      if (r && r.size >= MAX_PER_ROOM) return send(ws, { t: 'error', code: 'limit_reached' });
      if (!r) rooms.set(name, r = new Map());
      c.room = name; c.presence = {};
      r.set(c.peer, c);
      send(ws, { t: 'joined', peer: c.peer, room: name });
      for (const o of r.values()) if (o !== c) send(ws, { t: 'p', peer: o.peer, presence: o.presence });
    } else if (m.t === 'p' && c.room) {
      if (!m.presence || typeof m.presence !== 'object' || Array.isArray(m.presence)) return;
      c.presence = m.presence;
      const msg = JSON.stringify({ t: 'p', peer: c.peer, presence: m.presence });
      for (const o of rooms.get(c.room).values()) if (o !== c && o.ws.readyState === 1) o.ws.send(msg);
    } else if (m.t === 'leave') leave(c);
  });
  ws.on('close', () => leave(c));
  ws.on('error', () => leave(c));
  ws.c = c;
});

// drop players whose connection died without saying goodbye
setInterval(() => {
  for (const ws of wss.clients) {
    if (!ws.c.alive) { ws.terminate(); continue; }
    ws.c.alive = false; ws.ping();
  }
}, 10000);

server.listen(PORT, () => console.log(`Ship Squad server listening on port ${PORT}`));
