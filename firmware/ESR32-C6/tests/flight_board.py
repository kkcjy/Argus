"""Compile the CF21BL controller offline against deterministic board stubs."""
from pathlib import Path
import subprocess
import tempfile

firmware = Path(__file__).resolve().parents[2]
bee = firmware / "crazyflie-firmware-argus/src/modules/src/bee_uart2bee"
assert (firmware / "common/flight_link.h").read_bytes() == (bee / "flight_link.h").read_bytes()

test = r'''
#include <assert.h>
#include "flight_link.h"
#define M2T(x) (x)
#define COMMANDER_PRIORITY_HIGHLEVEL 1
static int priority, starts, lands, moves;
static bool armed;
static int commanderGetActivePriority(void) { return priority; }
static bool crtpCommanderHighLevelIsStopped(void) { return true; }
static bool supervisorRequestArming(bool on) { armed = on; return true; }
static void crtpCommanderHighLevelStop(void) {}
static int crtpCommanderHighLevelTakeoff(float h,float d) { starts++; return 0; }
static int crtpCommanderHighLevelLand(float h,float d) { lands++; return 0; }
static int crtpCommanderHighLevelGoTo(float x,float y,float z,float yaw,float d,bool rel) {
    assert(rel && x == .1f);
    moves++;
    return 0;
}
'''
source = (bee / "argus.c").read_text()
test += source[source.index("static flight_status_t"):source.index("static void sample")]
test += source[source.index("static void releaseControl"):source.index("static void controlTask")]
test += r'''
static void sendOp(uint32_t tick, uint32_t id, uint8_t op) {
    state.tick = tick;
    flight_cmd_t cmd = {.tick=tick, .owner=id, .op=op};
    dispatch(&cmd);
}
int main(void) {
    assert(flight_crc("123456789",9)==0x31c3);
    flight_cmd_t cmd = {.owner=42,.tick=20,.op=ARM}, parsed;
    flight_wrap(&cmd,sizeof cmd,BEE_COMMAND,0);
    unsigned used=0, hits=0;
    uint8_t *bytes=(uint8_t *)&cmd;
    for (int i=0; i<2; i++) {
        bytes[5]^=1;
        for (unsigned j=0; j<sizeof cmd; j++)
            hits+=flight_feed(&parsed,&used,sizeof parsed,BEE_COMMAND,bytes[j]);
    }
    assert(hits==1 && parsed.owner==42);
    state.flags=FC_VALID|FC_CAN_ARM;
    sendOp(10,42,ARM);
    assert(!armed);
    state.flags|=FC_FLOW;
    sendOp(20,42,ARM);
    assert(armed && owner==42);
    state.flags=FC_ARMED|FC_FLOW|FC_VALID;
    sendOp(30,43,TAKEOFF);
    sendOp(30,42,TAKEOFF);
    assert(!starts);
    sendOp(40,42,TAKEOFF);
    assert(starts==1);
    state.flags|=FC_FLYING;
    sendOp(50,42,XP);
    assert(!moves);
    for (int t=100; t<=2200; t+=100) {
        sendOp(t,42,KEEP);
        watchdog();
    }
    sendOp(2250,42,XP);
    assert(moves==1);
    state.tick=2800;
    watchdog();
    assert(lands==1 && landing);
    state.tick=5700;
    watchdog();
    assert(armed);
    state.flags&=~FC_FLYING;
    watchdog();
    assert(!owner && !armed);
    state.flags=FC_VALID|FC_CAN_ARM|FC_FLOW;
    dispatch(&cmd);
    assert(!armed);
    sendOp(5900,42,ARM);
    state.flags|=FC_ARMED;
    priority=2;
    watchdog();
    assert(!owner && armed && lands==1);
}
'''
with tempfile.TemporaryDirectory() as tmp:
    exe = Path(tmp) / "test"
    subprocess.run(["cc", "-Wall", "-Werror", "-I", firmware / "common", "-x", "c", "-", "-o", exe],
                   input=test.encode(), check=True)
    subprocess.run([exe], check=True)
print("Bee framing and flight controller tests passed")
