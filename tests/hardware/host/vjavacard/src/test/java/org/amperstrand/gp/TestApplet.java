package org.amperstrand.gp;

import javacard.framework.APDU;
import javacard.framework.Applet;
import javacard.framework.ISO7816;
import javacard.framework.ISOException;
import javacard.framework.Util;

/** An applet for the life-cycle checks: registers under its instance AID, echoes data. */
public class TestApplet extends Applet {
    public static void install(byte[] buffer, short offset, byte length) {
        new TestApplet().register(buffer, (short) (offset + 1), buffer[offset]);
    }

    public void process(APDU apdu) {
        if (selectingApplet()) {
            if (apdu.getBuffer()[ISO7816.OFFSET_P2] != 0) {
                // its own policy: the FCI is the one answer it gives to a SELECT
                ISOException.throwIt(ISO7816.SW_CONDITIONS_NOT_SATISFIED);
            }
            return;
        }
        byte[] buf = apdu.getBuffer();
        short lc = apdu.setIncomingAndReceive();
        Util.arrayCopyNonAtomic(buf, ISO7816.OFFSET_CDATA, buf, (short) 0, lc);
        apdu.setOutgoing();
        apdu.setOutgoingLength(lc);
        apdu.sendBytes((short) 0, lc);
    }
}
