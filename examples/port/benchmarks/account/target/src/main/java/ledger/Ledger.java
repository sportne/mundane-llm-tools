package ledger;

public interface Ledger {
    long balance();
    long remaining();
    boolean deposit(long amount);
    boolean withdraw(long amount);
    boolean transfer(Ledger to, long amount);
    void nextDay();
}
