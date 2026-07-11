@echo off
REM Show this Windows PC's IPv4 address(es) so you can point the Mac client at it.
REM Use the address on the same subnet as your Mac (the wired Ethernet one).

echo EthStream - your PC's IPv4 addresses:
echo ---------------------------------------
ipconfig | findstr /C:"IPv4 Address"
echo ---------------------------------------
echo On the Mac run:  python client.py --host ^<one-of-the-above^> --port 9000
pause
