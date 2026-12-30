package com.example.shop.crm;

import com.example.shop.common.BaseDO;

/** A sales clue. */
@Data
@TableName("crm_clue")
public class Clue extends BaseDO {
    private static final long serialVersionUID = 1L;

    @TableField("p_id")
    private Long pId;

    @TableField(value = "biz_type")
    private String bizType;

    // the customer this clue is about
    @References("dst_crm.customer_info.id")
    private Long customerId;

    /**
     * the account that owns it
     * @references dst_user.c_account.id
     */
    private Long ownerId;

    @TableField(fill = FieldFill.INSERT)
    private Date createTime;

    @TableField(exist = false)
    private List<Long> ids;
}
