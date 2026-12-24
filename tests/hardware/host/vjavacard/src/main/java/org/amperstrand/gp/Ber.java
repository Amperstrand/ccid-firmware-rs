package org.amperstrand.gp;

import java.io.ByteArrayOutputStream;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/** BER-TLV encoding and reading as far as the card manager needs it. */
final class Ber {
    private Ber() {
    }

    static String hex(byte[] b) {
        StringBuilder sb = new StringBuilder(b.length * 2);
        for (byte x : b) {
            sb.append(String.format("%02X", x));
        }
        return sb.toString();
    }

    static byte[] unhex(String h) {
        h = h.replaceAll("\\s", "");
        byte[] out = new byte[h.length() / 2];
        for (int i = 0; i < out.length; i++) {
            out[i] = (byte) Integer.parseInt(h.substring(2 * i, 2 * i + 2), 16);
        }
        return out;
    }

    static boolean aidOk(byte[] aid) {
        return aid != null && aid.length >= 5 && aid.length <= 16;
    }

    /** BER length: short form, then 81, 82, 83. */
    static byte[] length(int n) {
        if (n < 0x80) {
            return new byte[]{(byte) n};
        }
        if (n < 0x100) {
            return new byte[]{(byte) 0x81, (byte) n};
        }
        if (n < 0x10000) {
            return new byte[]{(byte) 0x82, (byte) (n >> 8), (byte) n};
        }
        return new byte[]{(byte) 0x83, (byte) (n >> 16), (byte) (n >> 8), (byte) n};
    }

    /** One-byte tag. */
    static byte[] tlv(int tag, byte[] value) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        out.write(tag);
        out.writeBytes(length(value.length));
        out.writeBytes(value);
        return out.toByteArray();
    }

    /** Two-byte tag (0x9F70 and the like). */
    static byte[] tlv2(int tag, byte[] value) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        out.write(tag >> 8);
        out.write(tag & 0xFF);
        out.writeBytes(length(value.length));
        out.writeBytes(value);
        return out.toByteArray();
    }

    static byte[] cat(byte[]... parts) {
        int n = 0;
        for (byte[] p : parts) {
            n += p.length;
        }
        byte[] out = new byte[n];
        int off = 0;
        for (byte[] p : parts) {
            System.arraycopy(p, 0, out, off, p.length);
            off += p.length;
        }
        return out;
    }

    /** The TLV objects of a string of them; null if the string is malformed. */
    static List<Object[]> parse(byte[] data) {
        List<Object[]> out = new ArrayList<>();
        int pos = 0;
        while (pos < data.length) {
            int first = data[pos++] & 0xFF;
            int tag = first;
            if ((first & 0x1F) == 0x1F) {
                int b;
                do {
                    if (pos >= data.length) {
                        return null;
                    }
                    b = data[pos++] & 0xFF;
                    tag = (tag << 8) | b;
                } while ((b & 0x80) != 0);
            }
            if (pos >= data.length) {
                return null;
            }
            int len = data[pos++] & 0xFF;
            int n = 0;
            if ((len & 0x80) != 0) {
                n = len & 0x7F;
                if (n == 0 || n > 3 || pos + n > data.length) {
                    return null;
                }
                len = 0;
                for (int i = 0; i < n; i++) {
                    len = (len << 8) | (data[pos++] & 0xFF);
                }
            }
            if (pos + len > data.length) {
                return null;
            }
            out.add(new Object[]{tag, Arrays.copyOfRange(data, pos, pos + len)});
            pos += len;
        }
        return out;
    }
}
