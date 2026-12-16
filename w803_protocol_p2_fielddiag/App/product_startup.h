#ifndef PRODUCT_STARTUP_H
#define PRODUCT_STARTUP_H
#include <stddef.h>
#include <stdint.h>
#define BOOT_POLICY_BYTES 16u
#define BOOT_REQUIRED 255u
#define BOOT_UNSUPPORTED (15u<<10)
enum {BOOT_RESOURCES=1u,BOOT_HOST_UART=2u,BOOT_RADAR_UART=4u,BOOT_RNG=8u,
      BOOT_CONFIG=16u,BOOT_POLICY=32u,BOOT_LINK=64u,BOOT_RADAR_INIT=128u,
      BOOT_INSTALL=256u,BOOT_SAMPLING=512u};
enum {BOOT_LOCAL=0,BOOT_WAIT_SOURCE=1,BOOT_READY=2,BOOT_STARTING=3,
      BOOT_VERIFY_DATA=4,BOOT_RUNNING=5,BOOT_STOPPED=6,BOOT_FAULT=7};
enum {BOOT_ERR_NONE=0,BOOT_ERR_RESOURCES=1,BOOT_ERR_HOST_UART=2,BOOT_ERR_RADAR_UART=3,
      BOOT_ERR_RNG=4,BOOT_ERR_CONFIG=5,BOOT_ERR_POLICY=6,BOOT_ERR_SOURCE_TIMEOUT=7,
      BOOT_ERR_VERSION=8,BOOT_ERR_RADAR_INIT=9,BOOT_ERR_CONTROL=10,
      BOOT_ERR_INSTALL=11,BOOT_ERR_SAMPLE_TIMEOUT=12,BOOT_ERR_SAMPLE_STALE=13};
typedef struct {uint32_t revision;uint16_t source_timeout_ms,frame_timeout_ms;uint8_t automatic;} BootPolicy;
typedef struct {
    BootPolicy policy,active_policy;
    uint32_t began,stage_at,sequence,tested,passed,failed,warnings;
    uint32_t radar_tested,radar_passed,radar_failed,frame_base,frames,frame_at,last_remote;
    uint32_t start_at,last_push_sequence,last_push_at;
    uint16_t reason;
    uint8_t stage,enforced,ready,auto_attempted,auto_inhibited,stored,have_remote,had_monitoring;
} ProductStartup;
struct P1State;
void boot_policy_default(BootPolicy *);
void boot_policy_encode(const BootPolicy *,uint8_t *);
int boot_policy_decode(const uint8_t *,size_t,BootPolicy *);
void startup_init(ProductStartup *,uint32_t);
void startup_check(ProductStartup *,uint32_t,int,unsigned,uint32_t);
void startup_stage(ProductStartup *,unsigned,unsigned,uint32_t);
void startup_remote(ProductStartup *,uint32_t,uint32_t,uint32_t,uint32_t,uint32_t);
void startup_stop(ProductStartup *,uint32_t);
void startup_step(struct P1State *,uint32_t);
void startup_body(const struct P1State *,uint8_t *,uint32_t);
#endif
