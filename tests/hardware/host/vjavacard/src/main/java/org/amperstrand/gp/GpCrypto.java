package org.amperstrand.gp;

import java.util.Arrays;

import org.bouncycastle.crypto.BlockCipher;
import org.bouncycastle.crypto.engines.AESEngine;
import org.bouncycastle.crypto.engines.DESEngine;
import org.bouncycastle.crypto.engines.DESedeEngine;
import org.bouncycastle.crypto.modes.CBCBlockCipher;
import org.bouncycastle.crypto.params.KeyParameter;
import org.bouncycastle.crypto.params.ParametersWithIV;

/**
 * The card-side primitives of SCP02 and SCP03, on the Bouncy Castle API that
 * jCardSim ships. Composition follows the reference implementation the
 * fleet's cards were proven with (GlobalPlatformPro @ 5d8b0960:
 * GPCrypto.mac_3des, GPCrypto.mac_des_3des, GPCrypto.scp03_kdf). The values
 * are locked by {@link CardManagerTest} against test/tools/gp_kat.txt of
 * specter-diy PR #61, RFC 4493 and FIPS 81.
 */
public final class GpCrypto {
    private static final byte[] ZERO8 = new byte[8];

    private GpCrypto() {
    }

    /** 0x80 then zeros up to a block boundary (ISO 7816-4 / GP padding). */
    static byte[] pad80(byte[] data, int blockSize) {
        byte[] out = Arrays.copyOf(data, (data.length / blockSize + 1) * blockSize);
        out[data.length] = (byte) 0x80;
        return out;
    }

    static byte[] desEcb(byte[] block8, byte[] key8) {
        return encrypt(new DESEngine(), key8, block8);
    }

    static byte[] aesEcb(byte[] block16, byte[] key16) {
        return encrypt(new AESEngine(), key16, block16);
    }

    static byte[] desCbc(byte[] data, byte[] key8, byte[] iv8) {
        return cbc(new DESEngine(), key8, iv8, data);
    }

    /** Takes a 16 byte key (K1 K2, used as K1 K2 K1) or a 24 byte one. */
    static byte[] des3Cbc(byte[] data, byte[] key, byte[] iv8) {
        return cbc(new DESedeEngine(), key, iv8, data);
    }

    /** 3DES-CBC-MAC with 80-padding: the cryptograms of SCP02. */
    static byte[] fullMac(byte[] data, byte[] key16, byte[] iv8) {
        byte[] last = des3Cbc(pad80(data, 8), key16, iv8);
        return Arrays.copyOfRange(last, last.length - 8, last.length);
    }

    /**
     * The C-MAC of SCP02 ("retail MAC", 80-padded), computed from a chaining
     * value: everything but the last block runs under single DES with the first
     * half of the key, the last block under 3DES.
     */
    static byte[] retailMac(byte[] key16, byte[] data, byte[] icv8) {
        byte[] blocks = pad80(data, 8);
        byte[] des = Arrays.copyOf(key16, 8);
        byte[] x = icv8.clone();
        for (int off = 0; off + 8 < blocks.length; off += 8) {
            x = encrypt(new DESEngine(), des, xor(x, blocks, off));
        }
        return encrypt(new DESedeEngine(), key16, xor(x, blocks, blocks.length - 8));
    }

    /** AES-CMAC per RFC 4493 (not part of the Bouncy Castle subset jCardSim ships). */
    static byte[] aesCmac(byte[] key16, byte[] message) {
        byte[] k1 = dbl(aesEcb(new byte[16], key16));
        byte[] k2 = dbl(k1);
        int n = Math.max(1, (message.length + 15) / 16);
        int lastLen = message.length - 16 * (n - 1);
        boolean complete = lastLen == 16;
        byte[] last = new byte[16];
        System.arraycopy(message, 16 * (n - 1), last, 0, Math.max(lastLen, 0));
        if (!complete) {
            last[lastLen < 0 ? 0 : lastLen] = (byte) 0x80;
        }
        byte[] x = new byte[16];
        for (int i = 0; i < n - 1; i++) {
            x = aesEcb(xor(x, 0, message, 16 * i), key16);
        }
        xor(x, 0, last, 0);
        return aesEcb(xor(x, 0, complete ? k1 : k2, 0), key16);
    }

    private static byte[] dbl(byte[] block) {
        byte[] out = new byte[16];
        int carry = 0;
        for (int i = 15; i >= 0; i--) {
            int v = (block[i] & 0xFF) << 1 | carry;
            out[i] = (byte) v;
            carry = v >> 8;
        }
        if (carry != 0) {
            out[15] ^= (byte) 0x87;
        }
        return out;
    }

    /** The SCP03 key derivation function (counter between label and context). */
    static byte[] scp03Kdf(byte[] key16, int constant, byte[] context, int bits) {
        byte[] a = new byte[15];
        a[11] = (byte) constant;
        a[13] = (byte) (bits >> 8);
        a[14] = (byte) bits;
        int blocks = (bits + 127) / 128;
        byte[] out = new byte[blocks * 16];
        for (int i = 1; i <= blocks; i++) {
            byte[] in = Arrays.copyOf(a, a.length + 1 + context.length);
            in[15] = (byte) i;
            System.arraycopy(context, 0, in, 16, context.length);
            System.arraycopy(aesCmac(key16, in), 0, out, (i - 1) * 16, 16);
        }
        return Arrays.copyOf(out, bits / 8);
    }

    /** An SCP02 session key: 3DES-CBC from a zero IV over constant | sequence | zeros. */
    static byte[] scp02Derive(byte[] master16, int c1, int c2, byte[] sequence2) {
        byte[] in = new byte[16];
        in[0] = (byte) c1;
        in[1] = (byte) c2;
        in[2] = sequence2[0];
        in[3] = sequence2[1];
        return des3Cbc(in, master16, ZERO8);
    }

    private static byte[] encrypt(BlockCipher engine, byte[] key, byte[] block) {
        engine.init(true, new KeyParameter(key));
        byte[] out = new byte[engine.getBlockSize()];
        engine.processBlock(block, 0, out, 0);
        return out;
    }

    private static byte[] cbc(BlockCipher engine, byte[] key, byte[] iv, byte[] data) {
        CBCBlockCipher cbc = new CBCBlockCipher(engine);
        int size = cbc.getBlockSize();
        if (data.length % size != 0) {
            throw new IllegalArgumentException("not a whole number of blocks");
        }
        cbc.init(true, new ParametersWithIV(new KeyParameter(key), iv));
        byte[] out = new byte[data.length];
        for (int off = 0; off < data.length; off += size) {
            cbc.processBlock(data, off, out, off);
        }
        return out;
    }

    /** a[0..8] ^= b[off..off+8] */
    private static byte[] xor(byte[] a, byte[] b, int off) {
        for (int i = 0; i < 8; i++) {
            a[i] ^= b[off + i];
        }
        return a;
    }

    /** a[0..16] ^= b[0..16] */
    private static byte[] xor(byte[] a, int aOff, byte[] b, int bOff) {
        for (int i = 0; i < 16; i++) {
            a[aOff + i] ^= b[bOff + i];
        }
        return a;
    }
}
