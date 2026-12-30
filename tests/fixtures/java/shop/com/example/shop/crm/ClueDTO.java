package com.example.shop.crm;

public class ClueDTO {
    @References("dst_crm.customer_info.id")
    private Long customerId;

    @TableField(exist = false)
    @References("dst_crm.crm_clue.id")
    private Long displayId;
}
