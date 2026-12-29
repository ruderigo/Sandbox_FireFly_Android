"""Sealed voice notes: the format, against Team Stump's example (claude/memo-voice-notes-sealed.md).

    python3 run_voice_format.py

A note bob sealed to appy, whole (Wi-Fi) and in two pieces (LoRa), with the same test keys as
run_e2e.py. Then our own: pieces of one packet each, in Codec 2 and in Opus, nothing lost.
"""
import base64, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "app", "src", "main", "python"))
import RNS
from RNS.vendor import umsgpack
from firefly import audio, e2e

APPY_PRIVATE = "59980d68febd8329c5c0cdaada910d47a0b80a36d86e7a71f38cef261930fdfd82f906e9fcf3e5f0d1e4b86b6d567ffaac86e11e6a588b67c54f51cef914f2ed"
BOB_PRIVATE = "d7dd2051f3e87589aed077a0f54694fafe2e658c7e47baee1eb14a9734eaf85c0ce9cf34bc0ecd54565b1cec8f9877c9418bbb75f24f75fa8d60171d22d3d244"
BOB_ADDRESS = "309fbb954a899b3e77384154c89ad229"
WHOLE = "Kxs38ho5pSZd03G7jiUz7XUU9yx0DT/RvVymZWsMma4qKUIACh1bkxVgEoUhEdpjVs4Un/VnNo4NaykUCOJ+S6A/x3/Dtx1nqDKb5YETiHaHpCIbERTRZ5tgwEcXRso/5++wP8XNe3gfCRUSUL+n7PangdDyibrvEvTHRrpuwiNPgi7OHSZPQANNINEscr9AJumcfFTFtyI9CIVYhcF7LbbDCc1T2K5rvaXzSDWw4d6GpD2oInhe5hK5a/zvBs4nYyuFH61WxTrzSLaML4ZugzzhbftDqHm6wuPDrm3Qm71F5djNkpS3oCbc34XN6puDZ/CNHlgprIFfmCfZ59nOFzoV2E91hEb7BsiWmLtNP7/vQZvfB0UAq7zLeHWTR7/OkXElaq1TSrkPZoR95hapUu4EhePM9X26x8HH8IIgqilVOgkggI/FZUXw/xEGpeBdO6g1TtZr2qEfc44YC/to9sspenjX6cQzf7lerXmeV8GdY7iVa1UJJ33PvN6lbqoDFu7atdy+3C20Kdu1pd6O3/uYggeavrNz3DpOtEneFyJ0iHSSumX947deBYH12fA4kHI8+Y7UX15YhNehkuRd1AFsxyXGa82YDFE8yhQXipb1cO+KIqf4eeSZgNwj19qge4W1sj4zZmRMYgFtGGAeUVl2RQYW7Q0QqCVRjDEVnc8="
PIECES = [
    "Kxs38ho5pSZd03G7jiUz7YD0tNraNX25jWKL3vHvBpD9hJY++aLxPIjZlUSDFhdTYivy3aCbvfkB6Z0gXFnd6wcAoGYN6X0Bizazg2a8c6H7metd9W8udLsjCvcerJs8hbyM2I0PdrU9h5Xvvg4UC6pJZYSwj0BrEymFbUo4V2lviD2SasKo4t6l3q3qILCmlCcYl0Iz3qZF8fEDSCf6ZGMXhBF3KA731VEsarxUUrb3nLX2UlvnNrRyzYsQDMhTwlMqwuUR8XTKBkWEjKMSjCK9ME7Hf0VQvlK+xKGF7hvc09TbsevlPUz6i/yHi3co0rRQblEpHmdIVbhqPzC3wzVwsj5UXVO/EsLdqGNtC2iDcgc3Ed3RkOBe5d/mBNwPjs8XUGaY5wQ2pNLyZNI+/T1jOxC9yMMkL6D4LvTRuiT6Y5Cab36YGqpqVnBCm70dIqGTw7SLrWuZttZKp2XZQu5uHw4zOwcmr6hUKoneGYK3ltUtzO7cy1eu1j3W4b5T+czOBzNHbSemxPkcZrBApcTkX4tlwVl85Cey9o6MH+2i4KQlizzs0+d+wPYf1FiadFNaWzHUP9VlS1JOd7nhPvJAM9lcI/mcazgDTWz1DQ8S7L0Kbmp5a/XFUUbKwnxd",
    "Kxs38ho5pSZd03G7jiUz7fTQ1TPH9hQEgKaAuoMdL3e0q4wCb2fg14/2MSK70uRC/O4og80RPudUNWI6uxDc5PDXXfEyoEOIv1qmAGVn/jhO2KfQAmEFuD+QPKtLEJTbmLGSzIqN2USlGp5rXKu0lR53nDFglAPyzZqzL8yV25pidQNcj+4Jp627V2H2v3Z2wuRSJ85EFX8YDN0Pq0r6CVE4LKmjApFkMAw4N4cKLR8xathkxA6/6mWpD3XwzuQJzKtsrwvwnlZtqXREffUZYWQBJpdB7n/HmcMZGtxVPnh4ylbhXXTWBcCQ/Bc3gFxO6Om1FGSqT+2wCsMboXEcxCjA5i88qBMPe+4VLeEZTvs=",
]

fails = 0
def check(name, ok, detail=""):
    global fails
    print(("PASS " if ok else "FAIL ") + name + (f"  ({str(detail)[:400]})" if detail and not ok else ""))
    fails += 0 if ok else 1
def ident(private):
    i = RNS.Identity(create_keys=False)
    i.load_private_key(bytes.fromhex(private))
    return i

appy, bob = ident(APPY_PRIVATE), ident(BOB_PRIVATE)
appy_pub, bob_pub = appy.get_public_key().hex(), bob.get_public_key().hex()
appy_addr, bob_addr = e2e.addr_for(appy_pub), e2e.addr_for(bob_pub)
SOUND = bytes((i * 7) & 255 for i in range(300))

o = e2e.unseal(appy, "e2e1:" + WHOLE, from_pub_hex=bob_pub)
check("the whole note opens, from bob", o["from_addr"] == bob_addr == BOB_ADDRESS, o)
check("...its codec and its sound", o.get("voice") == (4, SOUND), o.get("voice"))
check("...2.0 s", audio.duration_ms(*o["voice"]) == 2000)
got = [e2e.unseal(appy, "e2e1:" + p, from_pub_hex=bob_pub) for p in PIECES]
check("the pieces open, numbered", [(g["piece"]["i"], g["piece"]["n"], g["piece"]["mode"]) for g in got] == [(0, 2, 4), (1, 2, 4)], got)
check("...of the same note", len({g["piece"]["note"] for g in got}) == 1)
check("...and make the same sound", b"".join(g["piece"]["bits"] for g in got) == SOUND)
check("a text is still only a text", "voice" not in e2e.unseal(bob, e2e.seal(appy, bob_pub, bob_addr, appy_addr, "hi", 1.0)))

for mode, bits in ((4, os.urandom(2250)), (9, os.urandom(6000)), (3, os.urandom(1500)), (16, os.urandom(13400))):
    cut = e2e.cut_note(mode, bits, 7)
    sizes = [len(umsgpack.packb([1766900000.25, b"", text.encode(), fields])) for text, fields in cut]
    check(f"mode {mode}: each piece fits one packet", max(sizes) <= e2e.PIECE_MAX and len(cut) <= e2e.MAX_PIECES, (max(sizes), len(cut)))
    back = [e2e.unseal(bob, e2e.as_line(e2e.seal_note(appy, bob_pub, bob_addr, appy_addr, t, f, 1.5 + i)), from_pub_hex=appy_pub)["piece"]
            for i, (t, f) in enumerate(cut)]
    check(f"mode {mode}: nothing lost on the way", b"".join(p["bits"] for p in back) == bits and {p["mode"] for p in back} == {mode})
    if mode != 16:
        frame = audio.CODEC2_FRAMES[mode][0]
        check(f"mode {mode}: whole frames, so each plays alone", all(len(p["bits"]) % frame == 0 for p in back))
check("Codec 2 1200: 252 bytes of sound in a piece", len(e2e.sound_of(e2e.cut_note(4, bytes(600), 1)[0][1])["piece"]["bits"]) == 252)
try:
    e2e.cut_note(16, bytes(40000), 1); check("more than 64 pieces: refused", False)
except ValueError:
    check("more than 64 pieces: refused", True)

for name, f in {"no fields": None, "a piece past the last": {0xFB: "vn", 0xFC: [1, 2, 2, 16, b"x"]}, "no sound": {0xFB: "vn", 0xFC: [1, 0, 2, 16]},
                "too many pieces": {0xFB: "vn", 0xFC: [1, 0, 65, 16, b"x"]}, "not numbers": {0xFB: "vn", 0xFC: ["1", 0, 2, 16, b"x"]},
                "an empty note": {7: [4, b""]}, "text for sound": {7: [4, "abc"]}}.items():
    check(f"{name}: nothing taken from it", e2e.sound_of(f) == {}, e2e.sound_of(f))
check("something else in the custom fields: an ordinary note", e2e.sound_of({7: [4, b"abcdef"], 0xFB: "other", 0xFC: [1, 0, 2, 4]}) == {"voice": (4, b"abcdef")})

print("ALL VOICE-FORMAT TESTS PASSED" if fails == 0 else f"{fails} VOICE-FORMAT TEST(S) FAILED")
sys.stdout.flush(); os._exit(1 if fails else 0)       # (not through the shutdown of LXMF, which can hang)
