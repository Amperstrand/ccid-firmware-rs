package org.amperstrand.gp;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/**
 * An executable load file as LOAD delivers it: the CAP components
 * concatenated in load-file order, each behind a one-byte tag and a
 * two-byte size (GP 2.3.1 Annex B).
 *
 * Layout reference: the Header and Applet component layouts are the ones
 * specter-diy PR #61 reads (keystore/javacard/gp/capfile.py) and
 * GlobalPlatformPro's pro.javacard.capfile produces (CAPFile.getCode()).
 */
public final class LoadFile {
    /** GP 2.2.1 11.6.2.3: the LOAD data block is tag C4, length, image. */
    static final int TAG_LOAD_FILE_DATA_BLOCK = 0xC4;
    static final int TAG_HEADER = 0x01;
    static final int TAG_APPLET = 0x03;
    static final int MAX_IMAGE = 65536;

    private static final byte[] MAGIC_A = {(byte) 0xDE, (byte) 0xCA, (byte) 0xFF, (byte) 0xED};
    private static final byte[] MAGIC_B = {(byte) 0xDE, (byte) 0xCA, (byte) 0xFF, (byte) 0xC0};
    /** What a card loads; Descriptor (0B) and Debug (0C) stay out of the image. */
    private static final Set<Integer> LOADABLE = new HashSet<>(
            Arrays.asList(1, 2, 3, 4, 5, 6, 7, 8, 9, 10));

    public final byte[] packageAid;
    public final List<byte[]> appletAids = new ArrayList<>();
    public final byte[] image;
    public final int capMajor;
    public final int capMinor;
    public final int packageVersionMajor;
    public final int packageVersionMinor;
    public final List<Integer> components = new ArrayList<>();

    private LoadFile(byte[] packageAid, byte[] image, int capMajor, int capMinor, int pkgMajor,
            int pkgMinor) {
        this.packageAid = packageAid;
        this.image = image;
        this.capMajor = capMajor;
        this.capMinor = capMinor;
        this.packageVersionMajor = pkgMajor;
        this.packageVersionMinor = pkgMinor;
    }

    /** One LOAD data block: C4 | length | image. */
    public static LoadFile parseBlock(byte[] block, int maxImage) throws GpException {
        if (block.length < 2 || (block[0] & 0xFF) != TAG_LOAD_FILE_DATA_BLOCK) {
            throw GpException.of(GpException.SW_WRONG_DATA);
        }
        int pos = 1;
        int first = block[pos++] & 0xFF;
        int len = first;
        if ((first & 0x80) != 0) {
            int n = first & 0x7F;
            if (n == 0 || n > 2 || pos + n > block.length) {
                throw GpException.of(GpException.SW_WRONG_DATA);
            }
            len = 0;
            for (int i = 0; i < n; i++) {
                len = (len << 8) | (block[pos++] & 0xFF);
            }
        }
        if (pos + len != block.length) {
            throw GpException.of(GpException.SW_WRONG_DATA);
        }
        if (len > maxImage) {
            throw GpException.of(GpException.SW_NOT_ENOUGH_MEMORY);
        }
        return parseImage(Arrays.copyOfRange(block, pos, block.length));
    }

    public static LoadFile parseImage(byte[] image) throws GpException {
        int off = 0;
        byte[] packageAid = null;
        int capMajor = 0;
        int capMinor = 0;
        int pkgMajor = 0;
        int pkgMinor = 0;
        List<byte[]> applets = new ArrayList<>();
        List<Integer> tags = new ArrayList<>();
        boolean headerSeen = false;
        while (off < image.length) {
            if (off + 3 > image.length) {
                throw GpException.of(GpException.SW_WRONG_DATA);
            }
            int tag = image[off] & 0xFF;
            int size = ((image[off + 1] & 0xFF) << 8) | (image[off + 2] & 0xFF);
            byte[] body = Arrays.copyOfRange(image, off + 3, off + 3 + size);
            if (body.length != size) {
                throw GpException.of(GpException.SW_WRONG_DATA);
            }
            if (!headerSeen) {
                if (tag != TAG_HEADER) {
                    // a ZIP, a .class file or garbage, recognised before anything links
                    throw GpException.of(GpException.SW_WRONG_DATA);
                }
                headerSeen = true;
            }
            if (!LOADABLE.contains(tag) || tags.contains(tag)) {
                throw GpException.of(GpException.SW_WRONG_DATA);
            }
            tags.add(tag);
            if (tag == TAG_HEADER) {
                // magic (4) | CAP minor | CAP major | flags | pkg minor | pkg major | AID len | AID
                if (body.length < 12) {
                    throw GpException.of(GpException.SW_WRONG_DATA);
                }
                byte[] magic = Arrays.copyOf(body, 4);
                if (!Arrays.equals(magic, MAGIC_A) && !Arrays.equals(magic, MAGIC_B)) {
                    throw GpException.of(GpException.SW_WRONG_DATA);
                }
                capMinor = body[4] & 0xFF;
                capMajor = body[5] & 0xFF;
                pkgMinor = body[7] & 0xFF;
                pkgMajor = body[8] & 0xFF;
                int aidLen = body[9] & 0xFF;
                if (aidLen == 0 || 10 + aidLen != body.length) {
                    throw GpException.of(GpException.SW_WRONG_DATA);
                }
                packageAid = Arrays.copyOfRange(body, 10, body.length);
                if (!Ber.aidOk(packageAid)) {
                    throw GpException.of(GpException.SW_WRONG_DATA);
                }
            } else if (tag == TAG_APPLET) {
                // count, then per applet: AID length, AID, install method offset (2)
                if (body.length < 1) {
                    throw GpException.of(GpException.SW_WRONG_DATA);
                }
                int count = body[0] & 0xFF;
                int p = 1;
                for (int i = 0; i < count; i++) {
                    if (p + 3 > body.length) {
                        throw GpException.of(GpException.SW_WRONG_DATA);
                    }
                    int aidLen = body[p] & 0xFF;
                    p += 1;
                    if (aidLen < 5 || p + aidLen + 2 > body.length) {
                        throw GpException.of(GpException.SW_WRONG_DATA);
                    }
                    applets.add(Arrays.copyOfRange(body, p, p + aidLen));
                    p += aidLen + 2;
                }
                if (p != body.length) {
                    throw GpException.of(GpException.SW_WRONG_DATA);
                }
            }
            off += 3 + size;
        }
        if (packageAid == null) {
            throw GpException.of(GpException.SW_WRONG_DATA);
        }
        LoadFile lf = new LoadFile(packageAid, image, capMajor, capMinor, pkgMajor, pkgMinor);
        lf.appletAids.addAll(applets);
        lf.components.addAll(tags);
        return lf;
    }
}
