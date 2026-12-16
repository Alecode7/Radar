/* RS6130 calibration selection shared by firmware and native fault tests.
 * Caller provides SDK types/APIs and the ant_calib_data RAM cache.
 * Startup only reads Flash. Only -ENOENT selects the firmware reference.
 */
#ifndef MMW_ANT_CALIB_RS6130_IMPL_H
#define MMW_ANT_CALIB_RS6130_IMPL_H

static const uint32_t calib_reference_runtime[3] = {
    0x04edfc2dU, 0x06e5fb7eU, 0xf8010221U
};
static const char *calib_active_source = "NOT_APPLIED";
static int calib_last_record_len = 0;
static int calib_last_apply_ret = -EAGAIN;

/* Flash stores the negative of Rx2. Negate both int16 lanes modulo 2^16,
 * including -32768, without relying on signed narrowing or signed shifts.
 */
static uint32_t rs6130_calib_reverse_rx2(uint32_t word)
{
    uint32_t real = (0U - (word & 0xffffU)) & 0xffffU;
    uint32_t imag = (0U - (word >> 16)) & 0xffffU;
    return real | (imag << 16);
}

static int rs6130_calib_apply_runtime(const uint32_t runtime[3],
                                    uint32_t gain, uint32_t fcw_phase,
                                    const char *source, int record_len)
{
    uint32_t matrix[MMW_CALIB_DATA_LEN >> 2] = {0};
    int ret;
    matrix[0] = runtime[0];
    matrix[5] = runtime[1];
    matrix[10] = runtime[2];
    matrix[15] = gain;
    matrix[16] = fcw_phase & 0xffffU;
    matrix[17] = fcw_phase >> 16;
    ret = mmw_calibration_data((uint8_t *)matrix, sizeof(matrix));
    calib_last_record_len = record_len;
    calib_last_apply_ret = ret;
    /* Do not claim that an unsuccessful hardware apply changed active data. */
    if (ret == 0) {
        memcpy(ant_calib_data, runtime, sizeof(calib_reference_runtime));
        calib_active_source = source;
    }
    calib_printk("CALIB_APPLY SOURCE=%s RECORD_LEN=%d APPLY_RET=%d ACTIVE_SOURCE=%s\n",
                 source, record_len, ret, calib_active_source);
    if (ret == 0) {
        for (int i = 0; i < 3; ++i) {
            calib_printk("CALIB_ACTIVE ANT=%d RE=%d IM=%d WORD=0x%08lx\n",
                         i, (int)(int16_t)(runtime[i] & 0xffffU),
                         (int)(int16_t)(runtime[i] >> 16),
                         (unsigned long)runtime[i]);
        }
    }
    return ret;
}

static int rs6130_ant_calib_load(void)
{
    uint32_t record[HWINFO_SIZE_NVM_MMW_CALIB / sizeof(uint32_t)] = {0};
    uint32_t runtime[3];
    int len;
    calib_printk("CALIB_POLICY FW=V30_CALREF_20261124 PRIORITY=FLASH_THEN_FW_REFERENCE STARTUP_FLASH_WRITE=0\n");
    len = KVF_Load(HWINFO_ID_NVM_ANT_CALIB_1T3R, record, sizeof(record));
    if (len == HWINFO_SIZE_NVM_MMW_CALIB) {
        runtime[0] = record[0];
        runtime[1] = record[1];
        runtime[2] = rs6130_calib_reverse_rx2(record[2]);
        return rs6130_calib_apply_runtime(runtime, record[3], record[4],
                                         "FLASH", len);
    }
    if (len == -ENOENT) {
        /* Same coefficients, gain, FCW and phase as the selected reference
         * record. Never use the mutable RAM cache as the fallback defaults.
         */
        return rs6130_calib_apply_runtime(calib_reference_runtime, 2048U,
                                         0x3cc91000U, "FW_REFERENCE", len);
    }
    calib_last_record_len = len;
    calib_last_apply_ret = len < 0 ? len : -EINVAL;
    calib_printk("CALIB_LOAD ERROR=%s RECORD_LEN=%d EXPECTED=%u RET=%d ACTIVE_SOURCE=%s\n",
                 len < 0 ? "READ_ERROR" : "LENGTH_MISMATCH", len,
                 (unsigned)HWINFO_SIZE_NVM_MMW_CALIB,
                 calib_last_apply_ret, calib_active_source);
    return calib_last_apply_ret;
}

#endif
