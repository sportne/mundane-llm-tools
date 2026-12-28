import java.util.*;
import ledger.*;

public class Trace {
    public static void main(String[] args) {
        Scanner input = new Scanner(System.in);
        Settlement book = new Book();
        while (input.hasNext()) {
            String cmd = input.next();
            int id = input.nextInt(), x = input.nextInt(), y = input.nextInt();
            long amount = input.nextLong(), limit = input.nextLong();
            int due = input.nextInt();
            int result = switch (cmd) {
                case "N" -> { book = new Book(); yield 0; }
                case "O" -> book.open(id, amount, limit) ? 1 : 0;
                case "F" -> book.freeze(id, x != 0) ? 1 : 0;
                case "C" -> book.credit(id, amount) ? 1 : 0;
                case "D" -> book.debit(id, amount) ? 1 : 0;
                case "X" -> book.close(id) ? 1 : 0;
                case "S" -> book.schedule(id, x, y, amount, due) ? 1 : 0;
                case "K" -> book.cancel(id) ? 1 : 0;
                case "P" -> book.settle();
                case "A" -> book.advance(due);
                default -> throw new IllegalArgumentException();
            };
            var row = new StringBuilder();
            row.append(result).append(" ").append(book.day()).append(" ").append(book.pending());
            for (int i = 1; i <= 4; ++i)
                row.append(" ").append(book.balance(i)).append(" ").append(book.remaining(i));
            for (int i = 1; i <= 9; ++i) row.append(" ").append(book.status(i).ordinal());
            for (int payment : book.history()) row.append(" ").append(payment);
            System.out.println(row);
        }
        Settlement sample = new Book();
        sample.open(1, 8, 8);
        sample.open(2, 0, 0);
        var snapshot = sample.history();
        sample.schedule(1, 1, 2, 3, 0);
        sample.settle();
        if (!snapshot.isEmpty()) throw new AssertionError("History changed");
        for (long bad : new long[]{-1, 4294967296L}) {
            if (sample.open(3, bad, 1) || sample.open(3, 1, bad) || sample.credit(1, bad)
                    || sample.debit(1, bad) || sample.schedule(2, 1, 2, bad, 1))
                throw new AssertionError("Accepted out of range " + bad);
        }
    }
}
