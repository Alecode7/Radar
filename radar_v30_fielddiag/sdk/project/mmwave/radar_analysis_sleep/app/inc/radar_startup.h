#ifndef RADAR_STARTUP_H
#define RADAR_STARTUP_H
#include <stdint.h>
typedef struct {uint32_t tested,passed,failed,frames;} RadarBootSnapshot;
void radar_boot_reset(void);
void radar_boot_check(uint32_t,int);
void radar_boot_frame(void);
RadarBootSnapshot radar_boot_get(void);
int radar_boot_ready(void);
#endif
