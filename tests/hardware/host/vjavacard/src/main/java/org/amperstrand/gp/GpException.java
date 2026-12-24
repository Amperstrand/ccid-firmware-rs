package org.amperstrand.gp;

/** A refusal the card manager answers with a status word. */
public final class GpException extends Exception {
    private static final long serialVersionUID = 1L;
    /** SW1SW2, e.g. 0x6A82. */
    public final int sw;

    GpException(int sw) {
        super(String.format("%04X", sw));
        this.sw = sw;
    }

    static final int SW_OK = 0x9000;
    static final int SW_MORE = 0x6310;
    static final int SW_VERIFICATION_FAILED = 0x6300;
    static final int SW_WRONG_LENGTH = 0x6700;
    static final int SW_INS_NOT_SUPPORTED = 0x6D00;
    static final int SW_FILE_NOT_FOUND = 0x6A82;
    static final int SW_WRONG_DATA = 0x6A80;
    static final int SW_NOT_ENOUGH_MEMORY = 0x6A84;
    static final int SW_WRONG_P1P2 = 0x6A86;
    static final int SW_ALREADY_EXISTS = 0x6A89;
    static final int SW_REF_DATA_NOT_FOUND = 0x6A88;
    static final int SW_FUNC_NOT_SUPPORTED = 0x6A81;
    static final int SW_SEC_STATUS_NOT_SATISFIED = 0x6982;
    static final int SW_AUTH_BLOCKED = 0x6983;
    static final int SW_NO_PRECEDING_INIT_UPDATE = 0x6986;
    static final int SW_CONDITIONS_NOT_SATISFIED = 0x6985;
    static final int SW_CARD_SPECIFIC = 0x6F00;

    static GpException of(int sw) {
        return new GpException(sw);
    }
}
