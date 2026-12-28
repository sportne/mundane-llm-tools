#pragma once

#include "account.h"
#include <map>
#include <set>
#include <vector>

// Single-threaded daily settlement. Account IDs and payment IDs are
// independent namespaces. All days are absolute, starting at day zero.
class Book {
public:
    using Amount = Account::Amount;
    using Id = int;

    struct Payment {
        Id id;
        Id from;
        Id to;
        Amount amount;
        int due;
    };

    enum class Status {
        Missing, Pending, Cancelled, Paid, Declined
    };

    bool open(Id id, Amount balance, Amount limit);
    bool close(Id id);
    bool freeze(Id id, bool frozen);
    bool credit(Id id, Amount amount);
    bool debit(Id id, Amount amount);
    bool schedule(Payment request);
    bool cancel(Id payment);

    int day() const;
    int settle();
    int advance(int days);
    int pending() const;
    long long balance(Id id) const;
    long long remaining(Id id) const;
    Status status(Id payment) const;
    std::vector<Id> history() const;

private:
    struct Entry {
        Payment request;
        Status status;
    };

    bool active(Id id) const;
    bool involves(Id id) const;
    bool pay(const Payment &request);

    int today = 0;
    std::map<Id, Account> accounts;
    std::set<Id> frozen;
    std::map<Id, Entry> payments;
    std::vector<Id> processed;
};
