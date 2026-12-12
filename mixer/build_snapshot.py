"""Build the Advent Walk 2026 snapshots on the XR18 (music only, one side)."""
from xair import *
import math, time

def fnorm(hz):   return math.log(hz / 20.0) / math.log(1000.0)          # 20 Hz .. 20 kHz
def gnorm(db):   return (db + 15.0) / 30.0                               # -15 .. +15 dB
def qnorm(q):    return math.log(10.0 / q) / math.log(10.0 / 0.3)        # Q 10 .. 0.3
def fader(db):   # X Air fader law, dB -> 0..1
    if db >= -10: return (db + 30) / 40
    if db >= -30: return (db + 50) / 80
    if db >= -60: return (db + 70) / 160
    return max(0.0, (db + 90) / 480)

def build(pan):
    # Silence every mic/instrument input and the effects returns (music only, no reverb on it).
    for n in range(1, 17):
        set("/ch/%02d/mix/on" % n, 0)
    for r in range(1, 5):
        set("/rtn/%d/mix/on" % r, 0)
    # Computer (USB 1-2, already mono from the Mac): on, unity, panned fully to the outside speaker.
    set("/rtn/aux/mix/on", 1)
    set("/rtn/aux/mix/lr", 1)
    set("/rtn/aux/mix/fader", fader(0.0))
    set("/rtn/aux/mix/pan", 0.0 if pan == "L" else 1.0)
    # Outdoor EQ on the music: low cut 90 Hz, small mud dip, a little presence.
    set("/rtn/aux/eq/on", 1)
    set("/rtn/aux/eq/1/type", 0); set("/rtn/aux/eq/1/f", fnorm(90))
    set("/rtn/aux/eq/2/type", 2); set("/rtn/aux/eq/2/f", fnorm(300));  set("/rtn/aux/eq/2/g", gnorm(-2.0)); set("/rtn/aux/eq/2/q", qnorm(1.4))
    set("/rtn/aux/eq/3/type", 2); set("/rtn/aux/eq/3/f", fnorm(3000)); set("/rtn/aux/eq/3/g", gnorm(+2.0)); set("/rtn/aux/eq/3/q", qnorm(1.0))
    # Gentle compression on the main output to lift quiet choral passages (limiter on FX3 stays as the safety net).
    set("/lr/dyn/on", 1)
    set("/lr/dyn/det", 1)                       # RMS
    set("/lr/dyn/thr", (-20.0 + 60.0) / 60.0)   # -20 dB
    set("/lr/dyn/ratio", 4)                     # 2.5:1
    set("/lr/dyn/knee", 3 / 5.0)
    set("/lr/dyn/attack", 20 / 120.0)
    set("/lr/dyn/release", math.log(250 / 5.0) / math.log(4000 / 5.0))
    set("/lr/dyn/mgain", 3 / 24.0)
    time.sleep(0.5)

def show():
    for p in ["ch/01/mix", "ch/06/mix", "ch/16/mix", "rtn/1/mix", "rtn/4/mix", "rtn/aux/mix",
              "rtn/aux/eq", "rtn/aux/eq/1", "rtn/aux/eq/2", "rtn/aux/eq/3", "rtn/aux/eq/4",
              "lr/mix", "lr/dyn", "lr/insert", "fx/3"]:
        print("  ", node(p))
