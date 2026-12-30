package com.example.shop.crm;

import org.apache.ibatis.annotations.Select;

@Mapper
@DS(Database.DST_CRM)
public interface ClueMapper extends BaseMapper<Clue> {
    @Select("SELECT id FROM crm_clue WHERE p_id = #{pid} AND status = #{status}")
    List<Long> findIds(@Param("pid") Long pid, @Param("status") String status);

    @Select("<script>SELECT COUNT(*) FROM crm_clue <where><if test=\"name != null\">name = #{name}</if></where></script>")
    long count(@Param("name") String name);

    Clue findById(@Param("id") Long id);
}
