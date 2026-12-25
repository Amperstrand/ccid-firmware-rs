package org.amperstrand.gp;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;
import java.util.zip.ZipOutputStream;

/**
 * The executable side of a CAP file: the ant-javacard package that carries
 * the CAP components, the applet AID to class map and the compiled classes.
 *
 * The load image is composed from the components in load-file order
 * (Header, Directory, Import, Applet, Class, Method, StaticField, Export,
 * ConstantPool, RefLocation: the order GlobalPlatformPro sends them, and
 * specter-diy's tools/gp/capimage.py), so it can be compared byte for byte
 * with what LOAD delivered.
 */
public final class CapBundle {
    static final String[] ORDER = {"Header", "Directory", "Import", "Applet", "Class", "Method",
        "StaticField", "Export", "ConstantPool", "RefLocation"};
    static final String CLASS_PREFIX = "APPLET-INF/classes/";

    public byte[] packageAid;
    public final byte[] image;
    /** applet AID hex to fully qualified class name, in the order the package declares. */
    public final Map<String, String> applets = new LinkedHashMap<>();
    /** The compiled classes, at the root of a JAR (what jCardSim's loader reads). */
    public final byte[] classesJar;

    private CapBundle(byte[] packageAid, byte[] image, byte[] classesJar) {
        this.packageAid = packageAid;
        this.image = image;
        this.classesJar = classesJar;
    }

    public String className(byte[] appletAid) {
        return applets.get(Ber.hex(appletAid));
    }

    /** Reads a CAP file (ZIP). */
    public static CapBundle read(byte[] capFile) throws IOException {
        Map<String, byte[]> components = new LinkedHashMap<>();
        String appletXml = null;
        ByteArrayOutputStream jar = new ByteArrayOutputStream();
        int classes = 0;
        try (ZipInputStream zip = new ZipInputStream(new java.io.ByteArrayInputStream(capFile));
                ZipOutputStream out = new ZipOutputStream(jar)) {
            ZipEntry entry;
            while ((entry = zip.getNextEntry()) != null) {
                byte[] content = readAll(zip);
                String name = entry.getName();
                String base = name.substring(name.lastIndexOf('/') + 1);
                if (name.endsWith(".cap") && base.endsWith(".cap")) {
                    components.put(base.substring(0, base.length() - 4), content);
                } else if (name.equals("APPLET-INF/applet.xml")) {
                    appletXml = new String(content, StandardCharsets.UTF_8);
                } else if (name.startsWith(CLASS_PREFIX) && name.endsWith(".class")) {
                    ZipEntry e = new ZipEntry(name.substring(CLASS_PREFIX.length()));
                    e.setTime(0);
                    out.putNextEntry(e);
                    out.write(content);
                    out.closeEntry();
                    classes++;
                }
            }
        }
        ByteArrayOutputStream image = new ByteArrayOutputStream();
        for (String name : ORDER) {
            byte[] component = components.get(name);
            if (component == null) {
                // Header, Directory, Class and Method make a CAP file; the rest is optional
                if (name.equals("Header") || name.equals("Directory") || name.equals("Class") || name.equals("Method")) {
                    throw new IOException("CAP file has no " + name + " component");
                }
                continue;
            }
            // each component file already carries its tag and size
            image.write(component);
        }
        if (classes == 0) {
            throw new IOException("CAP file carries no classes under " + CLASS_PREFIX);
        }
        CapBundle bundle = new CapBundle(null, image.toByteArray(), jar.toByteArray());
        LoadFile loadFile;
        try {
            loadFile = LoadFile.parseImage(bundle.image);
        } catch (GpException e) {
            throw new IOException("CAP file components do not form a load image: " + e.getMessage());
        }
        bundle.packageAid = loadFile.packageAid;
        if (appletXml != null) {
            Matcher m = Pattern.compile("<applet-class>\\s*([^<]+?)\\s*</applet-class>\\s*<applet-AID>\\s*([^<]+?)\\s*</applet-AID>")
                    .matcher(appletXml);
            while (m.find()) {
                bundle.applets.put(aidFromUri(m.group(2)), m.group(1));
            }
        }
        return bundle;
    }

    /** {@code //aid/B00B5111CB/01} or {@code //aid/B00B5111CB.01} to an AID hex string. */
    static String aidFromUri(String uri) {
        int at = uri.indexOf("/aid/");
        if (at < 0) {
            // a bare AID, or a URI of another kind, would otherwise lose its first characters
            throw new IllegalArgumentException("applet AID is not an //aid/ URI: " + uri);
        }
        String body = uri.substring(at + 5);
        return body.replace('/', ' ').replace('.', ' ').replace(" ", "").toUpperCase();
    }

    private static byte[] readAll(ZipInputStream in) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buf = new byte[8192];
        int n;
        while ((n = in.read(buf)) > 0) {
            out.write(buf, 0, n);
        }
        return out.toByteArray();
    }
}
