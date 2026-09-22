"""崩溃观察探针：每 60 秒用 socket 探一次 8770，写 data/soak.log

为什么不用 Get-NetTCPConnection：workspace-write 沙箱下 CIM 被拒（返回空但无报错），
会把「在跑」误判成「未监听」。socket 直连是沙箱内唯一可靠的存活判据。
用法：python -X utf8 tests/soak_probe.py [分钟数，默认 90]
"""
import pathlib
import socket
import sys
import time

LOG = pathlib.Path(__file__).resolve().parents[1] / 'data' / 'soak.log'
MINUTES = int(sys.argv[1]) if len(sys.argv) > 1 else 90


def up():
    try:
        with socket.create_connection(('127.0.0.1', 8770), timeout=3):
            return True
    except OSError:
        return False


def main():
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open('a', encoding='utf-8') as f:
        f.write('--- soak start %s (%d min) ---%s' % (time.strftime('%Y-%m-%d %H:%M:%S'), MINUTES, chr(10)))
        f.flush()
        down = 0
        for _ in range(MINUTES):
            time.sleep(60)
            ok = up()
            if not ok:
                down += 1
            f.write('%s up=%s down_total=%d%s' % (time.strftime('%H:%M:%S'), ok, down, chr(10)))
            f.flush()
        f.write('--- soak end down_total=%d ---%s' % (down, chr(10)))


if __name__ == '__main__':
    main()
