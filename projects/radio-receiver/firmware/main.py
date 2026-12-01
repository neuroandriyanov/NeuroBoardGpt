"""FM Radio Rev A. Copy to the Raspberry Pi Pico H as main.py."""

from machine import I2C, Pin
from time import sleep_ms, ticks_diff, ticks_ms


RDA_SEQUENTIAL = 0x10
BAND_BASE_KHZ = 87000
STEP_KHZ = 100
FIRST_CHANNEL = (87500 - BAND_BASE_KHZ) // STEP_KHZ
LAST_CHANNEL = (108000 - BAND_BASE_KHZ) // STEP_KHZ
START_CHANNEL = (98000 - BAND_BASE_KHZ) // STEP_KHZ


class Tuner:
    def __init__(self, bus):
        self.bus = bus
        self.channel = START_CHANNEL
        self.volume = 4
        self.bus.writeto(RDA_SEQUENTIAL, b"\x00\x02")  # 02h: SOFT_RESET
        sleep_ms(50)
        self.write(START_CHANNEL, muted=True)
        sleep_ms(110)
        self.tune(START_CHANNEL)

    def write(self, channel, *, tune=False, muted=False):
        power = 0x8001  # 02h: drive the outputs, enable the tuner, 32.768 kHz crystal
        if self.volume and not muted:
            power |= 0x4000  # DMUTE
        frequency = channel << 6  # 03h: Europe band, 100 kHz spacing
        if tune:
            frequency |= 0x0010
        audio = 0x0A00  # 04h: 50 us de-emphasis, soft mute
        gain = 0x88A0 | self.volume  # 05h: standard tuner settings and DAC gain
        payload = bytearray()
        for word in (power, frequency, audio, gain):
            payload.extend((word >> 8, word & 0xFF))
        self.bus.writeto(RDA_SEQUENTIAL, payload)

    def status(self):
        frame = self.bus.readfrom(RDA_SEQUENTIAL, 4)
        flags = (frame[0] << 8) | frame[1]  # 0Ah
        return flags, frame[2] >> 1  # 0Bh: RSSI

    def tune(self, channel):
        self.write(channel, muted=True)
        self.write(channel, tune=True, muted=True)
        start = ticks_ms()
        sleep_ms(35)
        while ticks_diff(ticks_ms(), start) < 700:
            flags, _ = self.status()
            if flags & 0x4000 and (flags & 0x03FF) == channel:
                self.write(channel)
                self.channel = channel
                return
            sleep_ms(10)
        raise RuntimeError("RDA5807M tune timeout")

    def step(self, delta):
        channel = self.channel + delta
        if channel > LAST_CHANNEL:
            channel = FIRST_CHANNEL
        elif channel < FIRST_CHANNEL:
            channel = LAST_CHANNEL
        self.tune(channel)

    def change_volume(self, delta):
        volume = min(15, max(0, self.volume + delta))
        if volume != self.volume:
            self.volume = volume
            self.write(self.channel)

    def report(self):
        flags, rssi = self.status()
        khz = BAND_BASE_KHZ + self.channel * STEP_KHZ
        mode = "ST" if flags & 0x0400 else "MONO"
        print(f"{khz // 1000}.{khz % 1000 // 100} MHz  {mode}  RSSI {rssi}  VOL {self.volume}")


class Button:
    def __init__(self, gpio):
        self.pin = Pin(gpio, Pin.IN, Pin.PULL_UP)
        self.state = self.candidate = 1
        self.changed_at = self.repeated_at = ticks_ms()
        self.repeat_interval = 500

    def event(self, now):
        value = self.pin.value()
        if value != self.candidate:
            self.candidate = value
            self.changed_at = now
        if value != self.state and ticks_diff(now, self.changed_at) >= 25:
            self.state = value
            if value == 0:
                self.repeated_at = now
                self.repeat_interval = 500
                return True
        if value == self.state == 0 and ticks_diff(now, self.repeated_at) >= self.repeat_interval:
            self.repeated_at = now
            self.repeat_interval = 120
            return True
        return False


def main():
    led = Pin("LED", Pin.OUT, value=0)
    bus = I2C(0, sda=Pin(4), scl=Pin(5), freq=100_000)
    while True:
        try:
            radio = Tuner(bus)
            controls = (
                (Button(10), radio.step, -1),           # S1  TUNE -
                (Button(11), radio.step, 1),            # S2  TUNE +
                (Button(12), radio.change_volume, -1),  # S3  VOL -
                (Button(13), radio.change_volume, 1),   # S4  VOL +
            )
            radio.report()
            led.on()
            while True:
                for button, action, delta in controls:
                    if button.event(ticks_ms()):
                        action(delta)
                        radio.report()
                sleep_ms(10)
        except (OSError, RuntimeError) as error:
            led.off()
            print("FM tuner:", error)
            sleep_ms(1500)


if __name__ == "__main__":
    main()
