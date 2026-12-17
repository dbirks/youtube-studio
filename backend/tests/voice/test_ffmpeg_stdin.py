"""A background job in a terminal must not be frozen by ffmpeg reading that terminal."""

import os
import pty
import subprocess
import sys
import wave

# The leader owns the terminal; its child decodes in a background process group.
# The kernel stops (SIGTTIN) a background group that reads the terminal.
LEADER = """
import fcntl, os, signal, sys, termios
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
child = os.fork()
if child == 0:
    os.setpgid(0, 0)
    from studio.voice.audio import decode_pcm
    os._exit(0 if len(decode_pcm(sys.argv[1])) > 0 else 1)
_, status = os.waitpid(child, os.WUNTRACED)
if os.WIFSTOPPED(status):
    os.killpg(child, signal.SIGKILL)
    sys.exit("frozen: ffmpeg read the terminal")
sys.exit(os.waitstatus_to_exitcode(status))
"""


def test_decode_in_a_background_job_is_not_frozen(tmp_path):
    clip = tmp_path / "clip.wav"
    with wave.open(str(clip), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * 16000 * 60)
    terminal, stdin = pty.openpty()
    try:
        done = subprocess.run(
            [sys.executable, "-c", LEADER, str(clip)],
            stdin=stdin,
            capture_output=True,
            start_new_session=True,
            timeout=60,
            check=False,
        )
    finally:
        os.close(stdin)
        os.close(terminal)
    assert done.returncode == 0, done.stderr.decode()
