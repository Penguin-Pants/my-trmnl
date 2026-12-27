# Build: my own firmware and server for a TRMNL OG e-ink display

## Goal
Full control of the device. No TRMNL code, account, cloud or protocol.
Content: my text, my pictures, weather and school tests that I enter by hand for each kid.

## Verified facts (esptool on my device)
- ESP32-C3 rev 0.4, 4 MB embedded flash, native USB serial on COM3 (Windows 11)
- Secure boot and flash encryption are disabled

## Hardware map
Taken from TRMNL's published source. NOT yet tested on my device.
- Panel: 7.5 inch, 800 x 480, UC81xx family
- SPI: SCK 7, MOSI 8, CS 6, DC 5, RST 10, BUSY 4
- Button: GPIO 2, active low (test it)
- Battery: ADC on GPIO 3, multiply the reading by 2
- Flashing mode: turn off, hold the round button, turn on

## Firmware
- PlatformIO with the Arduino framework.
- Display library: bb_epaper (profile EP75_800x480) or GxEPD2. Check the current docs first. Both are GPL.
- Cycle: wake, join 2.4 GHz Wi-Fi, fetch the image, draw, deep sleep.
- Image format: raw 1-bit, 800 x 480, exactly 48,000 bytes. No image decoding on the device.
- Send battery voltage to the server.
- The server sets the sleep time. Use a safe default if it does not.
- On any error: keep the current image and sleep. Do not retry in a loop (battery).
- Wake on timer and button.
- Wi-Fi name, password and server address go in a file that Git ignores.
- Before deep sleep, leave a few seconds at boot so that uploads stay easy.

## Server
- One Docker container with docker compose. It runs on my headless home server (SSH only).
- LAN only. No port forwarding.
- Endpoints: the raw image for the device and a PNG preview for me.
- Keep it small: Python and Pillow are enough.

### Web page (LAN only)
I set up everything in one simple page. No YAML or code edits for content.
- **Text:** write a message and choose a text size.
- **Pictures:** upload, crop to 800 x 480, convert to black and white with dithering.
- **Weather:** choose a city (default Stuttgart). Use Open-Meteo (no API key). Check its current terms. Cache the result.
- **School tests:** add, edit and delete tests by hand. Fields: kid, subject, date, note. I add the kid names. Hide past tests. Sort by date and show days left, grouped by kid. German date formats.
- Each content type is one screen. I can switch screens on or off and set their order.
- The device shows the next screen at each timed wake. A button press skips ahead.
- Set the refresh time on this page.
- Show a preview that matches the device image exactly.
- Show the last update time and a low battery warning on the screen.

Keep data in SQLite and a picture folder on a Docker volume. It holds data about my children. Never commit data, `.env` or screenshots with real names.

## Order of work (stop after each step and let me test)
1. Firmware draws a built-in test pattern. No Wi-Fi.
2. Firmware fetches a test image from the server.
3. Deep sleep, button wake and battery reading.
4. Web page with text.
5. Pictures.
6. Weather.
7. School tests.

## Rules
- Before the first upload, tell me what it overwrites.
- Never burn eFuses. Never enable secure boot or flash encryption.
- Never ask me to paste passwords into the chat. Tell me which file to edit.
- Keep the code small. No login system and no layout editor until I ask.
- Explain each command I must run. I am not a professional developer.
