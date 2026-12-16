#ifndef RADAR_STARTUP_IMPL_H
#define RADAR_STARTUP_IMPL_H
#include "radar_startup.h"
/* Single boot owner sets initialization results. The acquisition callback is
 * the sole frame-counter writer after reset. No IQ/algorithm math is changed. */
static volatile uint32_t boot_tested,boot_passed,boot_failed,boot_frames;
void radar_boot_reset(void) {boot_tested=boot_passed=boot_failed=boot_frames=0;}
void radar_boot_check(uint32_t bit,int passed) {
    if(passed) {boot_passed|=bit;boot_failed&=~bit;}else {boot_failed|=bit;boot_passed&=~bit;}
    boot_tested|=bit;
}
void radar_boot_frame(void) {boot_frames++;}
RadarBootSnapshot radar_boot_get(void) {
    RadarBootSnapshot b;b.tested=boot_tested;b.passed=boot_passed;b.failed=boot_failed;b.frames=boot_frames;return b;
}
int radar_boot_ready(void) {return boot_tested==15u && boot_passed==15u && boot_failed==0u;}
#endif
