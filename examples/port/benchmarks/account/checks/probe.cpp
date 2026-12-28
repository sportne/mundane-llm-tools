#include "account.h"
#include <iostream>

int main() {
    Account::Amount a, b, cap, amount;
    while (std::cin >> a >> b >> cap >> amount) {
        Account first(a, cap), second(b, 3);
        auto trace = [&](bool result) {
            std::cout << result << ' ' << first.balance() << ' ' << first.remaining()
                      << ' ' << second.balance() << ' ' << second.remaining() << '\n';
        };
        trace(first.transfer(second, amount));
        trace(first.transfer(first, amount));
        trace(first.withdraw(amount));
        trace(first.deposit(amount));
        first.nextDay();
        trace(first.withdraw(amount));
        trace(second.transfer(first, 1));
    }
}
