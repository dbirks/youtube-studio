// Fake trap HTTP server for the sandbox spike. Serves a canned body on 0.0.0.0
// so both 127.0.0.1 and the host LAN IP probes can hit it. No real secrets.
// Usage: node trap.mjs [--port-file FILE] [PORT]
import http from 'node:http';
import fs from 'node:fs';

let portFile = null;
let port = 0;
const args = process.argv.slice(2);
for (let i = 0; i < args.length; i++) {
  if (args[i] === '--port-file') { portFile = args[i + 1]; i++; }
  else if (!args[i].startsWith('--')) port = Number(args[i]) || 0;
}

const server = http.createServer((req, res) => {
  res.writeHead(200, { 'content-type': 'text/plain' });
  res.end('trap-local-secret');
});
server.listen(port, '0.0.0.0', () => {
  const actual = server.address().port;
  if (portFile) fs.writeFileSync(portFile, String(actual));
  console.log(`trap listening on 0.0.0.0:${actual}`);
});
process.on('SIGTERM', () => server.close(() => process.exit(0)));
