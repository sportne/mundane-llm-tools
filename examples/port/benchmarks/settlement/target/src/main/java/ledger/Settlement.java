package ledger;

import java.util.List;

public interface Settlement {
    enum Status { Missing, Pending, Cancelled, Paid, Declined }
    boolean open(int id, long balance, long limit);
    boolean close(int id);
    boolean freeze(int id, boolean frozen);
    boolean credit(int id, long amount);
    boolean debit(int id, long amount);
    boolean schedule(int id, int from, int to, long amount, int due);
    boolean cancel(int payment);
    int day();
    int settle();
    int advance(int days);
    int pending();
    long balance(int id);
    long remaining(int id);
    Status status(int payment);
    List<Integer> history();
}
