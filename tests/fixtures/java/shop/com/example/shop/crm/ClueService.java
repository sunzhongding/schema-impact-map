package com.example.shop.crm;

@Service
@DS("crm")
public class ClueService {
    @Autowired
    private ClueMapper clueMapper;

    @Autowired
    private CustomerInfoMapper customerInfoMapper;

    public Clue create(Clue clue) {
        clueMapper.insert(clue);
        return clue;
    }

    public int archive(Long id) {
        return clueMapper.delete(
            new LambdaUpdateWrapper<Clue>().eq(Clue::getOwnerId, id).set(Clue::getStatus, "archived"));
    }

    public CustomerInfo customer(Long id) {
        // a reference outside a wrapper is not a column: stream().map(CustomerInfo::getCustomerName)
        return customerInfoMapper.selectById(id);
    }
}
