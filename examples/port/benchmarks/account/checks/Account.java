package ledger;

// Independent positive control. Never copy into the model workspace.
public final class Account implements Ledger {
    private static final long MAX = 0xffff_ffffL;
    private final long limit;
    private long funds, allowance;
    public Account(long funds, long limit) {
        if (funds < 0 || funds > MAX || limit < 0 || limit > MAX)
            throw new IllegalArgumentException();
        this.funds = funds;
        this.limit = limit;
        nextDay();
    }
    public long balance() { return funds; }
    public long remaining() { return allowance; }
    public boolean deposit(long amount) {
        if (amount <= 0 || amount > MAX - funds) return false;
        funds += amount;
        return true;
    }
    public boolean withdraw(long amount) {
        if (amount <= 0 || amount > Math.min(funds, allowance)) return false;
        funds -= amount;
        allowance -= amount;
        return true;
    }
    public boolean transfer(Ledger other, long amount) {
        if (other == this || amount <= 0 || amount > Math.min(funds, allowance)) return false;
        return other.deposit(amount) && withdraw(amount);
    }
    public void nextDay() { allowance = limit; }
}
