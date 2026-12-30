package com.example.shop.common;

public abstract class BaseDO {
    /** primary key */
    @TableId("id")
    private Long id;

    @TableField("creator_id")
    private Long creatorId;

    @TableField("modifier_id")
    private Long modifierId;

    /** not a column */
    @TableField(exist = false)
    private String transientFlag;
}
