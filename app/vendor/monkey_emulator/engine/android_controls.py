"""Standard ADB controls for a selected local emulator endpoint."""
import subprocess
from pathlib import Path

class AndroidControls:
    def __init__(self, port, adb='adb'):
        if not isinstance(port, int) or not 1024 <= port <= 65535:
            raise ValueError('Invalid emulator port')
        self.serial = f'127.0.0.1:{port}'
        self.adb = adb

    def connect(self):
        return subprocess.run([self.adb, 'connect', self.serial], check=True, capture_output=True, text=True, timeout=15)

    def run(self, *args, timeout=30):
        return subprocess.run([self.adb, '-s', self.serial, *args], check=True, capture_output=True, timeout=timeout)

    def home(self):
        return self.run('shell', 'input', 'keyevent', 'KEYCODE_HOME')

    def back(self):
        return self.run('shell', 'input', 'keyevent', 'KEYCODE_BACK')

    def recent(self):
        return self.run('shell', 'input', 'keyevent', 'KEYCODE_APP_SWITCH')

    def install_apk(self, path):
        apk = Path(path).resolve(strict=True)
        if not apk.is_file() or apk.suffix.lower() != '.apk':
            raise ValueError('Select an APK file')
        return self.run('install', str(apk), timeout=180)

    def screenshot(self):
        return self.run('exec-out', 'screencap', '-p').stdout

    def rotate(self):
        result = self.run('shell', 'settings', 'get', 'system', 'user_rotation')
        current = int(result.stdout.strip() or b'0')
        self.run('shell', 'settings', 'put', 'system', 'accelerometer_rotation', '0')
        return self.run('shell', 'settings', 'put', 'system', 'user_rotation', str((current + 1) % 4))

    def key(self, keycode):
        if keycode not in ('KEYCODE_ENTER', 'KEYCODE_DEL', 'KEYCODE_TAB', 'KEYCODE_DPAD_UP', 'KEYCODE_DPAD_DOWN', 'KEYCODE_DPAD_LEFT', 'KEYCODE_DPAD_RIGHT'):
            raise ValueError('Unsupported navigation key')
        return self.run('shell', 'input', 'keyevent', keycode)

    def swipe(self, x1, y1, x2, y2, duration=300):
        values = (x1, y1, x2, y2, duration)
        if any(type(v) is not int or v < 0 for v in values) or not 50 <= duration <= 5000:
            raise ValueError('Invalid swipe')
        return self.run('shell', 'input', 'swipe', *map(str, values))
