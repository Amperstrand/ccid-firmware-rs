package org.amperstrand.gp;

import java.security.MessageDigest;
import java.util.Arrays;

/**
 * One secure channel session, from INITIALIZE UPDATE to the end of the card
 * session (GP 2.3.1 Annex E, SCP02 and SCP03).
 *
 * C-MAC only: every command to the card manager arrives as
 * CLA 84 | INS | P1 | P2 | Lc | data | MAC, the MAC covering
 * 84 | INS | P1 | P2 | Lc | data. The chaining value moves on every
 * MAC'd command whether or not the MAC verified, as cards do.
 */
final class SecureChannel {
    /** Level C-MAC (the only level the simulator implements). */
    static final int LEVEL_C_MAC = 0x01;

    final int scp;
    final int keyVersion;
    final byte[] hostChallenge;
    final byte[] cardChallenge;
    final byte[] cardCryptogram;
    final boolean shortChallenge;
    boolean authenticated;

    private final byte[] sEnc;
    private final byte[] sMac;
    private final byte[] hostCryptogram;
    private byte[] chainingValue;

    private SecureChannel(int scp, int keyVersion, byte[] sEnc, byte[] sMac, byte[] hostChallenge,
            byte[] cardChallenge, byte[] cardCryptogram, byte[] hostCryptogram) {
        this.scp = scp;
        this.keyVersion = keyVersion;
        this.sEnc = sEnc;
        this.sMac = sMac;
        this.hostChallenge = hostChallenge;
        this.cardChallenge = cardChallenge;
        this.cardCryptogram = cardCryptogram;
        this.hostCryptogram = hostCryptogram;
        this.shortChallenge = hostChallenge.length == 8;
        this.chainingValue = new byte[scp == 2 ? 8 : 16];
    }

    static SecureChannel scp02(int keyVersion, byte[] encMaster, byte[] macMaster, byte[] sequence,
            byte[] hostChallenge, byte[] cardChallenge) {
        byte[] sEnc = GpCrypto.scp02Derive(encMaster, 0x01, 0x82, sequence);
        byte[] sMac = GpCrypto.scp02Derive(macMaster, 0x01, 0x01, sequence);
        // Both cryptograms run over the host challenge and the 8 bytes the off-card
        // entity reads as the card challenge: sequence counter, then the 6 random bytes.
        byte[] card = Ber.cat(sequence, cardChallenge);
        byte[] cardCrypto = scp02CardCryptogram(sEnc, hostChallenge, card);
        byte[] hostCrypto = GpCrypto.fullMac(Ber.cat(card, hostChallenge), sEnc, new byte[8]);
        return new SecureChannel(2, keyVersion, sEnc, sMac, hostChallenge, cardChallenge, cardCrypto, hostCrypto);
    }

    /** What the card proves in INITIALIZE UPDATE: host challenge, then sequence counter and card challenge. */
    static byte[] scp02CardCryptogram(byte[] sEnc, byte[] hostChallenge, byte[] sequenceAndCardChallenge) {
        return GpCrypto.fullMac(Ber.cat(hostChallenge, sequenceAndCardChallenge), sEnc, new byte[8]);
    }

    static SecureChannel scp03(int keyVersion, byte[] encMaster, byte[] macMaster, byte[] hostChallenge,
            byte[] cardChallenge) {
        byte[] context = Ber.cat(hostChallenge, cardChallenge);
        byte[] sEnc = GpCrypto.scp03Kdf(encMaster, 0x04, context, 128);
        byte[] sMac = GpCrypto.scp03Kdf(macMaster, 0x06, context, 128);
        int bits = hostChallenge.length * 8;
        byte[] cardCrypto = GpCrypto.scp03Kdf(sMac, 0x00, context, bits);
        byte[] hostCrypto = GpCrypto.scp03Kdf(sMac, 0x01, context, bits);
        return new SecureChannel(3, keyVersion, sEnc, sMac, hostChallenge, cardChallenge, cardCrypto, hostCrypto);
    }

    /** What the off-card entity must prove in EXTERNAL AUTHENTICATE. */
    boolean verifiesHostCryptogram(byte[] claimed) {
        return MessageDigest.isEqual(hostCryptogram, claimed);
    }

    /**
     * Checks the C-MAC of a command and returns its payload.
     *
     * @throws GpException 6982 when the class is not 84 or the MAC does not verify
     */
    byte[] unwrap(int cla, int ins, int p1, int p2, byte[] data) throws GpException {
        if (cla != 0x84) {
            throw GpException.of(GpException.SW_SEC_STATUS_NOT_SATISFIED);
        }
        byte[] header = {(byte) 0x84, (byte) ins, (byte) p1, (byte) p2, (byte) data.length};
        byte[] calculated = null;
        byte[] next = null;
        // SCP03: the MAC is 8 bytes, or 16 in the S16 form GlobalPlatformPro signs with
        for (int macLen : scp == 2 ? new int[]{8} : new int[]{8, 16}) {
            if (data.length < macLen) {
                continue;
            }
            byte[] body = Arrays.copyOfRange(data, 0, data.length - macLen);
            byte[] mac;
            if (scp == 2) {
                mac = GpCrypto.retailMac(sMac, Ber.cat(header, body), chainingValue);
                next = GpCrypto.desEcb(mac, Arrays.copyOf(sMac, 8));
            } else {
                mac = GpCrypto.aesCmac(sMac, Ber.cat(chainingValue, header, body));
                next = mac;
            }
            calculated = mac;
            if (MessageDigest.isEqual(Arrays.copyOf(mac, macLen),
                    Arrays.copyOfRange(data, data.length - macLen, data.length))) {
                chainingValue = next;
                return body;
            }
        }
        if (scp == 2 && calculated != null) {
            // SCP02: the chaining value follows the MAC the card calculated, verified or not
            chainingValue = next;
        }
        throw GpException.of(GpException.SW_SEC_STATUS_NOT_SATISFIED);
    }
}

