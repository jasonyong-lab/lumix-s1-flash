/* LUMIX S1 V2.40 verified RTOS VA==PA symbols (Thumb entries have bit 0 set) */
PROVIDE(s1_clean_dcache_range  = 0x0026CDC5); /* 0x26cdc4 Thumb-2: void(const void *start, size_t len) */
PROVIDE(s1_isp_lut_upload_raw  = 0x0033873F); /* 0x33873e Thumb-2: void(isp_lut_upload_req_t *req) */

PROVIDE(s1_ptp_cmd_rec         = 0x0562DCE0); /* Fixed PTP command container */
PROVIDE(s1_ptp_resp_rec        = 0x0562DD00); /* Fixed PTP response container */
