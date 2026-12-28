import ledger.Account;
import java.util.Scanner;

public final class Probe {
    static void trace(Account a, Account b, boolean result) {
        System.out.println((result ? 1 : 0) + " " + a.balance() + " " + a.remaining()
                           + " " + b.balance() + " " + b.remaining());
    }
    public static void main(String[] args) {
        Scanner input = new Scanner(System.in);
        while (input.hasNextLong()) {
            long x = input.nextLong(), y = input.nextLong();
            long cap = input.nextLong(), amount = input.nextLong();
            Account a = new Account(x, cap), b = new Account(y, 3);
            trace(a, b, a.transfer(b, amount));
            trace(a, b, a.transfer(a, amount));
            trace(a, b, a.withdraw(amount));
            trace(a, b, a.deposit(amount));
            a.nextDay();
            trace(a, b, a.withdraw(amount));
            trace(a, b, b.transfer(a, 1));
        }
        Account account = new Account(5, 10);
        for (long amount : new long[]{-1, 4294967296L}) {
            for (int index = 0; index < 2; index++) {
                try {
                    new Account(index == 0 ? amount : 0, index == 1 ? amount : 0);
                    throw new AssertionError("Constructor accepted " + amount);
                } catch (IllegalArgumentException expected) { }
            }
            if (account.withdraw(amount) || account.deposit(amount)
                    || account.transfer(new Account(5, 5), amount) || account.balance() != 5
                    || account.remaining() != 10) {
                throw new AssertionError("Operation accepted " + amount);
            }
        }
    }
}
