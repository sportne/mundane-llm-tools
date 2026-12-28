#include "account.h"
#include <limits>

Account::Account(Amount balance, Amount dailyLimit)
    : funds(balance), limit(dailyLimit) {}

Account::Amount Account::balance() const {
    return funds;
}

Account::Amount Account::remaining() const {
    return limit - spent;
}

bool Account::canReceive(Amount amount) const {
    return amount != 0 && amount <= std::numeric_limits<Amount>::max() - funds;
}

bool Account::canSpend(Amount amount) const {
    return amount != 0 && amount <= funds && amount <= remaining();
}

bool Account::deposit(Amount amount) {
    if (!canReceive(amount)) {
        return false;
    }
    funds += amount;
    return true;
}

bool Account::withdraw(Amount amount) {
    if (!canSpend(amount)) {
        return false;
    }
    funds -= amount;
    spent += amount;
    return true;
}

bool Account::transfer(Account &to, Amount amount) {
    if (this == &to || !canSpend(amount) || !to.canReceive(amount)) {
        return false;
    }
    withdraw(amount);
    to.deposit(amount);
    return true;
}

void Account::nextDay() {
    spent = 0;
}
