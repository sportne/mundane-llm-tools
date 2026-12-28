#include "book.h"
#include <iostream>
#include <string>

int main() {
    Book b;
    char cmd;
    int id, x, y, d;
    unsigned int a, limit;
    while (std::cin >> cmd >> id >> x >> y >> a >> limit >> d) {
        int result = 0;
        switch (cmd) {
        case 'N': b = Book{}; break;
        case 'O': result = b.open(id, a, limit); break;
        case 'F': result = b.freeze(id, x != 0); break;
        case 'C': result = b.credit(id, a); break;
        case 'D': result = b.debit(id, a); break;
        case 'X': result = b.close(id); break;
        case 'S': result = b.schedule({id, x, y, a, d}); break;
        case 'K': result = b.cancel(id); break;
        case 'P': result = b.settle(); break;
        case 'A': result = b.advance(d); break;
        default: return 1;
        }
        std::cout << result << ' ' << b.day() << ' ' << b.pending();
        for (int i = 1; i <= 4; ++i)
            std::cout << ' ' << b.balance(i) << ' ' << b.remaining(i);
        for (int i = 1; i <= 9; ++i)
            std::cout << ' ' << static_cast<int>(b.status(i));
        for (int i : b.history())
            std::cout << ' ' << i;
        std::cout << '\n';
    }
}
