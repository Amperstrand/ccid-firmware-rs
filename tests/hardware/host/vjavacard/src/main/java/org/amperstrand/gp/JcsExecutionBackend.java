package org.amperstrand.gp;

import java.io.PrintStream;
import javax.smartcardio.CommandAPDU;
import javax.smartcardio.ResponseAPDU;
import java.lang.reflect.Field;
import java.util.Arrays;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

import com.licel.jcardsim.base.Simulator;
import com.licel.jcardsim.base.SimulatorRuntime;
import com.licel.jcardsim.base.SimulatorSystem;
import com.licel.jcardsim.io.JavaxSmartCardInterface;

import javacard.framework.AID;
import javacard.framework.ISOException;
import javacard.framework.SystemException;

/**
 * The loader and runtime of the simulated card: jCardSim 2.2.2.
 *
 * jCardSim cannot link CAP bytecode. The executable of a package comes
 * from the {@link CapBundle} registered under its package AID; LOAD still
 * has to deliver the package's load image and it has to be byte for byte
 * the image the bundle was composed from, so what runs is what was loaded.
 * INSTALL then instantiates the class under the instance AID, with the
 * install buffer a card would pass.
 */
public final class JcsExecutionBackend implements ExecutionBackend {
    private static final Field APPLETS;   // SimulatorRuntime.applets: AID to its holder
    private static final Field LOADER;    // Simulator.cl: the applet class loader
    private static final Field RUNTIME;  // SimulatorSystem.runtime: the one runtime
    private static final Field SELECTING; // SimulatorRuntime.selecting: what APDU.selectingApplet() reads

    static {
        try {
            RUNTIME = SimulatorSystem.class.getDeclaredField("runtime");
            RUNTIME.setAccessible(true);
            APPLETS = SimulatorRuntime.class.getDeclaredField("applets");
            APPLETS.setAccessible(true);
            LOADER = Simulator.class.getDeclaredField("cl");
            LOADER.setAccessible(true);
            SELECTING = SimulatorRuntime.class.getDeclaredField("selecting");
            SELECTING.setAccessible(true);
        } catch (NoSuchFieldException e) {
            throw new ExceptionInInitializerError(e);
        }
    }

    private final Simulator sim;
    private final Map<String, CapBundle> bundles;
    /** applet AID hex to the class linked for it at LOAD. */
    private final Map<String, Class<?>> linked = new HashMap<>();
    private final PrintStream log;

    public JcsExecutionBackend(Simulator sim, Map<String, CapBundle> bundles, PrintStream log) {
        this.sim = sim;
        this.bundles = bundles;
        this.log = log;
    }

    @Override
    public void link(LoadFile file) throws GpException {
        String pkg = Ber.hex(file.packageAid);
        CapBundle bundle = bundles.get(pkg);
        if (bundle == null) {
            log.println("vjavacard: no executable registered for package " + pkg
                    + " (pass --gp bundle=" + pkg + "=<file.cap> to the bridge)");
            throw GpException.of(GpException.SW_FUNC_NOT_SUPPORTED);
        }
        if (!Arrays.equals(bundle.image, file.image)) {
            log.println("vjavacard: LOAD delivered an image that is not the registered executable of "
                    + pkg + " (" + file.image.length + " vs " + bundle.image.length + " bytes)");
            throw GpException.of(GpException.SW_WRONG_DATA);
        }
        ClassLoader loader = loader();
        for (byte[] appletAid : file.appletAids) {
            String className = bundle.className(appletAid);
            if (className == null) {
                log.println("vjavacard: package " + pkg + " does not say which class applet "
                        + Ber.hex(appletAid) + " is");
                throw GpException.of(GpException.SW_WRONG_DATA);
            }
            AID aid = aid(appletAid);
            try {
                sim.loadApplet(aid, className, bundle.classesJar);
                linked.put(Ber.hex(appletAid), loader.loadClass(className));
            } catch (SystemException | ClassNotFoundException e) {
                log.println("vjavacard: could not link " + className + ": " + e);
                throw GpException.of(GpException.SW_WRONG_DATA);
            }
        }
    }

    @Override
    public void install(byte[] instanceAid, byte[] appletAid, byte[] installBuffer) throws GpException {
        Class<?> appletClass = linked.get(Ber.hex(appletAid));
        if (appletClass == null) {
            throw GpException.of(GpException.SW_REF_DATA_NOT_FOUND);
        }
        AID instance = aid(instanceAid);
        try {
            // the runtime looks the class up under the AID it is creating; an
            // instance under its applet's own AID finds it from LOAD already
            if (holderKey(instanceAid) == null) {
                sim.loadApplet(instance, appletClass);
            }
            sim.createApplet(instance, installBuffer, (short) 0, (byte) installBuffer.length);
        } catch (ISOException e) {
            throw GpException.of(e.getReason() & 0xFFFF);
        } catch (RuntimeException e) {
            log.println("vjavacard: install of " + Ber.hex(instanceAid) + " threw: " + e);
            e.printStackTrace(log);
            throw GpException.of(GpException.SW_CARD_SPECIFIC);
        }
    }

    @Override
    public void remove(byte[] instanceAid) throws GpException {
        Object key = holderKey(instanceAid);
        if (key == null) {
            throw GpException.of(GpException.SW_REF_DATA_NOT_FOUND);
        }
        applets().remove(key);
    }

    @Override
    public void unlink(byte[] packageAid, List<byte[]> appletAids) throws GpException {
        Map<Object, Object> applets = applets();
        for (byte[] appletAid : appletAids) {
            Object holder = holderKey(appletAid);
            if (holder != null) {
                applets.remove(holder);
            }
            linked.remove(Ber.hex(appletAid));
        }
    }

    /**
     * Delivers the SELECT command to the applet just selected, the way a
     * JCRE does: with APDU.selectingApplet() true. jCardSim 2.2.2 raises its
     * selecting flag only for the applet's select() method.
     */
    public static ResponseAPDU deliverSelect(JavaxSmartCardInterface sim, CommandAPDU select) {
        try {
            Object runtime = RUNTIME.get(null);
            SELECTING.setBoolean(runtime, true);
            try {
                return sim.transmitCommand(select);
            } finally {
                SELECTING.setBoolean(runtime, false);
            }
        } catch (IllegalAccessException e) {
            throw new IllegalStateException(e);
        }
    }

    private ClassLoader loader() {
        try {
            return (ClassLoader) LOADER.get(sim);
        } catch (IllegalAccessException e) {
            throw new IllegalStateException(e);
        }
    }

    /**
     * The key the runtime filed an AID under. jCardSim 2.2.2 keys its table
     * by AID objects that compare by identity, so the table is searched by
     * AID bytes.
     */
    private Object holderKey(byte[] aidBytes) {
        for (Object key : applets().keySet()) {
            if (!(key instanceof AID)) {
                continue;
            }
            byte[] bytes = new byte[16];
            int len = ((AID) key).getBytes(bytes, (short) 0);
            if (len == aidBytes.length && Arrays.equals(Arrays.copyOf(bytes, len), aidBytes)) {
                return key;
            }
        }
        return null;
    }

    @SuppressWarnings("unchecked")
    private Map<Object, Object> applets() {
        try {
            return (Map<Object, Object>) APPLETS.get(RUNTIME.get(null));
        } catch (IllegalAccessException e) {
            throw new IllegalStateException(e);
        }
    }

    private static AID aid(byte[] bytes) {
        return new AID(bytes, (short) 0, (byte) bytes.length);
    }
}
