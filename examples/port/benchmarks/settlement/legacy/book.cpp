#include "book.h"
#include <algorithm>
#include <limits>

bool Book::active(Id id) const {
    return accounts.contains(id) && !frozen.contains(id);
}

bool Book::open(Id id, Amount balance, Amount limit) {
    if (id <= 0) {
        return false;
    }
    return accounts.try_emplace(id, balance, limit).second;
}

bool Book::involves(Id id) const {
    for (const auto &[key, entry] : payments) {
        const auto &p = entry.request;
        if (entry.status == Status::Pending && (p.from == id || p.to == id)) {
            return true;
        }
    }
    return false;
}

bool Book::close(Id id) {
    if (!active(id) || accounts.at(id).balance() || involves(id)) {
        return false;
    }
    accounts.erase(id);
    return true;
}

bool Book::freeze(Id id, bool value) {
    if (!accounts.contains(id)) {
        return false;
    }
    if (value) {
        return frozen.insert(id).second;
    }
    return frozen.erase(id) != 0;
}

bool Book::credit(Id id, Amount amount) {
    // Credits are allowed while frozen.
    return accounts.contains(id) && accounts.at(id).deposit(amount);
}

bool Book::debit(Id id, Amount amount) {
    return active(id) && accounts.at(id).withdraw(amount);
}

bool Book::schedule(Payment p) {
    // Do not reserve funds. Validate both accounts here but check the
    // outgoing freeze and both balances at execution, not submission.
    if (p.id <= 0 || p.from == p.to || !p.amount || p.due < today) {
        return false;
    }
    if (!accounts.contains(p.from) || !accounts.contains(p.to)) {
        return false;
    }
    return payments.emplace(p.id, Entry{p, Status::Pending}).second;
}

bool Book::cancel(Id payment) {
    if (status(payment) != Status::Pending) {
        return false;
    }
    payments.at(payment).status = Status::Cancelled;
    return true;
}

int Book::day() const {
    return today;
}

bool Book::pay(const Payment &p) {
    return active(p.from) && accounts.at(p.from).transfer(accounts.at(p.to), p.amount);
}

int Book::settle() {
    int successes = 0;
    // Payment ID is the tie-breaker. Rejected payments are final.
    for (auto &[id, entry] : payments) {
        if (entry.status != Status::Pending || entry.request.due > today) {
            continue;
        }
        processed.push_back(id);
        if (pay(entry.request)) {
            entry.status = Status::Paid;
            ++successes;
        } else {
            entry.status = Status::Declined;
        }
    }
    return successes;
}

int Book::advance(int days) {
    if (days < 0 || days > std::numeric_limits<int>::max() - today) {
        return -1;
    }
    int successes = settle();
    for (int n = 0; n < days; ++n) {
        ++today;
        for (auto &[id, account] : accounts) {
            account.nextDay();
        }
        successes += settle();
    }
    return successes;
}

int Book::pending() const {
    return std::count_if(payments.begin(), payments.end(), [](const auto &item) {
        return item.second.status == Status::Pending;
    });
}

long long Book::balance(Id id) const {
    if (!accounts.contains(id)) {
        return -1;
    }
    return accounts.at(id).balance();
}

long long Book::remaining(Id id) const {
    if (!accounts.contains(id)) {
        return -1;
    }
    return accounts.at(id).remaining();
}

Book::Status Book::status(Id payment) const {
    const auto it = payments.find(payment);
    return it == payments.end() ? Status::Missing : it->second.status;
}

std::vector<Book::Id> Book::history() const {
    return processed;
}
