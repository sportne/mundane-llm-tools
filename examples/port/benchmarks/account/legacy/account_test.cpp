#include "account.h"
#include <gtest/gtest.h>

TEST(Account, ExactBalance) {
    Account account(50, 70);
    EXPECT_TRUE(account.withdraw(50));
    EXPECT_EQ(account.balance(), 0u);
    EXPECT_EQ(account.remaining(), 20u);
}

TEST(Account, DailyLimit) {
    Account account(150, 50);
    EXPECT_FALSE(account.withdraw(51));
    EXPECT_TRUE(account.withdraw(50));
    EXPECT_FALSE(account.withdraw(1));
    account.nextDay();
    EXPECT_TRUE(account.withdraw(1));
    EXPECT_EQ(account.balance(), 99u);
}

TEST(Account, Transfer) {
    Account source(80, 50);
    Account target(5, 10);
    EXPECT_TRUE(source.transfer(target, 40));
    EXPECT_EQ(target.balance(), 45u);
    EXPECT_EQ(source.balance(), 40u);
    EXPECT_EQ(source.remaining(), 10u);
    EXPECT_EQ(target.remaining(), 10u);
}
