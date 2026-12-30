package com.example.shop.crm;

@TableName(value = "customer_info", schema = "dst_crm")
public class CustomerInfo {
    @TableId
    private Long id;

    private String customerName;

    @References("dst_user.c_account.id")
    private Long ownerId;

    @References("dst_crm.crm_clue.p_id")
    private Long clueId;
}
