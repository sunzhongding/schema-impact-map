package com.example.shop.crm;

@Service
public class ClueServiceImpl extends ServiceImpl<ClueMapper, Clue> {
    public List<Clue> byCustomer(Long customerId) {
        return lambdaQuery()
                .eq(Clue::getCustomerId, customerId)
                .orderByDesc(Clue::getCreateTime)
                .list();
    }

    public void touch(Long id, String type) {
        lambdaUpdate()
                .set(Clue::getBizType, type)
                .eq(Clue::getId, id)
                .update();
        baseMapper.updateById(load(id));
    }

    public int countOf(String name) {
        return baseMapper.count(
            new LambdaQueryWrapper<Clue>().like(Clue::getBizType, name));
    }
}
