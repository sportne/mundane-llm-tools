package ledger;

import org.junit.Test;
import static org.junit.Assert.assertTrue;

public class LedgerTest {
    @Test public void ledgerContractIsAnInterface() {
        assertTrue(Ledger.class.isInterface());
    }
}
