package org.amperstrand.gp;

import java.util.List;

/**
 * Where the card manager gets its executable content from: what LOAD
 * links, INSTALL instantiates and DELETE removes.
 *
 * The card manager itself owns the registry, the secure channel and the
 * APDU behaviour; this is the card's loader and runtime.
 */
public interface ExecutionBackend {
    /** LOAD finished: make the package's applets known under their AIDs. */
    void link(LoadFile file) throws GpException;

    /**
     * INSTALL [for install]: create an instance and call its install()
     * with the GP install buffer: [len][AID][len][privileges][len+1][parameters].
     */
    void install(byte[] instanceAid, byte[] appletAid, byte[] installBuffer) throws GpException;

    /** DELETE of an application instance. */
    void remove(byte[] instanceAid) throws GpException;

    /** DELETE of an Executable Load File, after its instances are gone. */
    void unlink(byte[] packageAid, List<byte[]> appletAids) throws GpException;
}
