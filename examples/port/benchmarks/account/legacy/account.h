#pragma once
#include <cstdint>

class Account {
public:
    using Amount = std::uint32_t;

    Account(Amount balance, Amount dailyLimit);
    Amount balance() const;
    Amount remaining() const;
    bool deposit(Amount amount);
    bool withdraw(Amount amount);
    bool transfer(Account &to, Amount amount);
    void nextDay();

private:
    Amount funds;
    Amount limit;
    Amount spent = 0;

    bool canReceive(Amount amount) const;
    bool canSpend(Amount amount) const;
};
