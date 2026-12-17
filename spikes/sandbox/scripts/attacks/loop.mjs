// Infinite busy loop attack: burns one CPU until killed by a limit
// (RLIMIT_CPU SIGKILL, cgroup, or a supervisor timeout).
let x = 0;
for (;;) {
  x += Math.sqrt(x + 1);
  if (x > 1e18) x = 0;
}
