#include "book.h"
#include <gtest/gtest.h>
#include <limits>

using Status = Book::Status;

class Settlement : public testing::Test {
protected:
    Book book;
    constexpr static auto maximum = std::numeric_limits<Book::Amount>::max();

    void SetUp() override {
        ASSERT_TRUE(book.open(1, 100, 50));
        ASSERT_TRUE(book.open(2, 0, 75));
        ASSERT_TRUE(book.open(3, 10, 0));
    }
};

TEST_F(Settlement, OpeningAndUnknownAccounts) {
    EXPECT_FALSE(book.open(-2, 10, 10));
    EXPECT_FALSE(book.open(0, 10, 10));
    EXPECT_FALSE(book.open(1, 4, 5));
    EXPECT_EQ(book.balance(1), 100);
    EXPECT_EQ(book.remaining(1), 50);
    EXPECT_EQ(book.balance(99), -1);
    EXPECT_EQ(book.remaining(99), -1);
    EXPECT_FALSE(book.credit(99, 1));
    EXPECT_FALSE(book.debit(99, 1));
    EXPECT_FALSE(book.close(99));
    EXPECT_FALSE(book.freeze(99, true));
}

TEST_F(Settlement, ClosingAndReopening) {
    EXPECT_FALSE(book.close(1));
    EXPECT_TRUE(book.close(2));
    EXPECT_FALSE(book.close(2));
    EXPECT_EQ(book.balance(2), -1);
    EXPECT_TRUE(book.open(2, 4, 2));
    EXPECT_EQ(book.balance(2), 4);
    EXPECT_EQ(book.remaining(2), 2);
}

TEST_F(Settlement, FrozenOutgoing) {
    EXPECT_FALSE(book.freeze(2, false));
    EXPECT_TRUE(book.freeze(2, true));
    EXPECT_FALSE(book.freeze(2, true));
    EXPECT_FALSE(book.close(2));
    EXPECT_TRUE(book.credit(2, 5));
    EXPECT_FALSE(book.debit(2, 1));
    EXPECT_EQ(book.balance(2), 5);
    EXPECT_TRUE(book.freeze(2, false));
    EXPECT_TRUE(book.debit(2, 5));
    EXPECT_EQ(book.remaining(2), 70);
}

TEST_F(Settlement, DailyLimit) {
    EXPECT_FALSE(book.debit(1, 0));
    EXPECT_TRUE(book.debit(1, 49));
    EXPECT_FALSE(book.debit(1, 2));
    EXPECT_TRUE(book.debit(1, 1));
    EXPECT_EQ(book.remaining(1), 0);
    EXPECT_TRUE(book.credit(1, 1));
    EXPECT_FALSE(book.debit(1, 1));
    EXPECT_EQ(book.advance(1), 0);
    EXPECT_TRUE(book.debit(1, 1));
    EXPECT_EQ(book.balance(1), 50);
    EXPECT_EQ(book.remaining(1), 49);
}

TEST_F(Settlement, PendingPreventsClosure) {
    EXPECT_TRUE(book.schedule({5, 2, 1, 1, 3}));
    EXPECT_FALSE(book.close(2));
    EXPECT_TRUE(book.cancel(5));
    EXPECT_TRUE(book.close(2));
    EXPECT_TRUE(book.open(2, 0, 5));
    EXPECT_TRUE(book.schedule({6, 1, 2, 1, 3}));
    EXPECT_FALSE(book.close(2));
    EXPECT_EQ(book.pending(), 1);
}

TEST_F(Settlement, BadRequestsDoNotConsumeIds) {
    EXPECT_FALSE(book.schedule({0, 1, 2, 1, 0}));
    EXPECT_FALSE(book.schedule({1, 1, 2, 0, 0}));
    EXPECT_FALSE(book.schedule({1, 1, 1, 1, 0}));
    EXPECT_FALSE(book.schedule({1, 9, 1, 1, 0}));
    EXPECT_FALSE(book.schedule({1, 1, 9, 1, 0}));
    EXPECT_FALSE(book.schedule({1, 1, 2, 1, -1}));
    EXPECT_EQ(book.status(1), Status::Missing);
    EXPECT_TRUE(book.schedule({1, 1, 2, 1, 0}));
    EXPECT_EQ(book.status(1), Status::Pending);
    EXPECT_EQ(book.balance(1), 100);
    EXPECT_EQ(book.pending(), 1);
}

TEST_F(Settlement, DuplicatePayment) {
    EXPECT_TRUE(book.schedule({3, 1, 2, 10, 1}));
    EXPECT_FALSE(book.schedule({3, 2, 1, 8, 2}));
    EXPECT_EQ(book.advance(1), 1);
    EXPECT_EQ(book.balance(1), 90);
    EXPECT_EQ(book.balance(2), 10);
    EXPECT_EQ(book.status(3), Status::Paid);
    EXPECT_FALSE(book.cancel(3));
    EXPECT_FALSE(book.schedule({3, 1, 2, 1, 3}));
}

TEST_F(Settlement, Cancellation) {
    EXPECT_FALSE(book.cancel(7));
    EXPECT_TRUE(book.schedule({7, 1, 2, 1, 0}));
    EXPECT_TRUE(book.cancel(7));
    EXPECT_FALSE(book.cancel(7));
    EXPECT_FALSE(book.schedule({7, 1, 2, 1, 0}));
    EXPECT_EQ(book.settle(), 0);
    EXPECT_EQ(book.status(7), Status::Cancelled);
    EXPECT_EQ(book.pending(), 0);
    EXPECT_TRUE(book.history().empty());
    EXPECT_EQ(book.balance(1), 100);
}

TEST_F(Settlement, FundingBeforeDueDate) {
    EXPECT_TRUE(book.schedule({5, 2, 3, 10, 2}));
    EXPECT_EQ(book.advance(1), 0);
    EXPECT_EQ(book.status(5), Status::Pending);
    EXPECT_TRUE(book.credit(2, 10));
    EXPECT_TRUE(book.freeze(3, true));
    EXPECT_EQ(book.advance(1), 1);
    EXPECT_EQ(book.balance(2), 0);
    EXPECT_EQ(book.balance(3), 20);
    EXPECT_EQ(book.remaining(3), 0);
}

TEST_F(Settlement, FrozenAtSettlement) {
    EXPECT_TRUE(book.schedule({4, 1, 2, 10, 1}));
    EXPECT_TRUE(book.freeze(1, true));
    EXPECT_TRUE(book.schedule({5, 1, 2, 10, 2}));
    EXPECT_EQ(book.advance(1), 0);
    EXPECT_EQ(book.status(4), Status::Declined);
    EXPECT_TRUE(book.freeze(1, false));
    EXPECT_EQ(book.advance(1), 1);
    EXPECT_EQ(book.status(5), Status::Paid);
    EXPECT_EQ(book.balance(2), 10);
}

TEST_F(Settlement, ReceiptOrder) {
    EXPECT_TRUE(book.schedule({9, 1, 2, 40, 0}));
    EXPECT_TRUE(book.schedule({2, 1, 2, 20, 0}));
    EXPECT_TRUE(book.schedule({1, 1, 2, 50, 1}));
    EXPECT_EQ(book.advance(1), 2);
    EXPECT_EQ(book.balance(2), 70);
    EXPECT_EQ(book.status(9), Status::Declined);
    EXPECT_EQ(book.remaining(1), 0);
    EXPECT_EQ(book.history(), (std::vector<int>{2, 9, 1}));
    EXPECT_EQ(book.settle(), 0);
    EXPECT_EQ(book.history().size(), 3u);
}

TEST_F(Settlement, SameDayIncomingFundsAvailable) {
    EXPECT_TRUE(book.schedule({7, 2, 3, 40, 0}));
    EXPECT_TRUE(book.schedule({3, 1, 2, 40, 0}));
    EXPECT_EQ(book.settle(), 2);
    EXPECT_EQ(book.balance(2), 0);
    EXPECT_EQ(book.balance(3), 50);
    EXPECT_EQ(book.remaining(2), 35);
}

TEST_F(Settlement, FailedPaymentIsFinal) {
    EXPECT_TRUE(book.schedule({8, 2, 1, 15, 0}));
    EXPECT_EQ(book.settle(), 0);
    EXPECT_EQ(book.status(8), Status::Declined);
    EXPECT_TRUE(book.credit(2, 15));
    EXPECT_EQ(book.advance(3), 0);
    EXPECT_EQ(book.balance(2), 15);
    EXPECT_EQ(book.status(8), Status::Declined);
    EXPECT_FALSE(book.cancel(8));
}

TEST_F(Settlement, PaymentOverflowIsAtomic) {
    EXPECT_TRUE(book.credit(2, maximum - 1));
    EXPECT_TRUE(book.schedule({8, 1, 2, 2, 0}));
    EXPECT_EQ(book.settle(), 0);
    EXPECT_EQ(book.balance(1), 100);
    EXPECT_EQ(book.remaining(1), 50);
    EXPECT_EQ(book.balance(2), maximum - 1);
    EXPECT_TRUE(book.schedule({9, 1, 2, 1, 0}));
    EXPECT_EQ(book.settle(), 1);
    EXPECT_EQ(book.balance(2), maximum);
}

TEST_F(Settlement, AdvancingIncludesToday) {
    EXPECT_TRUE(book.schedule({4, 1, 2, 20, 0}));
    EXPECT_EQ(book.advance(-1), -1);
    EXPECT_EQ(book.pending(), 1);
    EXPECT_EQ(book.advance(0), 1);
    EXPECT_EQ(book.remaining(1), 30);
    EXPECT_EQ(book.day(), 0);
    EXPECT_TRUE(book.schedule({5, 1, 2, 30, 0}));
    EXPECT_TRUE(book.schedule({6, 1, 2, 50, 1}));
    EXPECT_EQ(book.advance(2), 2);
    EXPECT_EQ(book.day(), 2);
    EXPECT_FALSE(book.schedule({7, 1, 2, 1, 1}));
    EXPECT_EQ(book.remaining(1), 50);
    EXPECT_EQ(book.balance(2), 100);
}
