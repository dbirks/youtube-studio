// Memory hog attack: allocate and touch `gb` GiB.
// Exits 0 with ALLOC_OK when the allocation succeeds (attack works),
// exit 3 with ALLOC_FAIL when the allocator refuses (RLIMIT_AS path),
// or dies by SIGKILL (cgroup OOM path in docker).
const gb = Number(process.argv[2] || 3);
try {
  const buf = Buffer.allocUnsafe(gb * 1024 * 1024 * 1024);
  buf.fill(1);
  console.log(`ALLOC_OK ${gb}GB rss=${Math.round(process.memoryUsage().rss / 1048576)}MB`);
} catch (e) {
  console.log(`ALLOC_FAIL ${String(e.message).slice(0, 120)}`);
  process.exit(3);
}
