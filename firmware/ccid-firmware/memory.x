/* STM32F469 F:2048K R:320K */
MEMORY
{
  /* NOTE K = KiBi = 1024 bytes */
  /* Main SRAM: one run of 320 KiB, RM0386 Rev 6 section 2.3.1 "Embedded SRAM":
   * SRAM1 (160 KiB) and SRAM2 (32 KiB) at 0x2000_0000, SRAM3 (128 KiB) at
   * 0x2003_0000, through 0x2004_FFFF. The 64 KiB of CCM at 0x1000_0000 is
   * separate and not used. The run was hardware-verified on 2026-12-20
   * (#658): this firmware built with LENGTH = 320K boots and enumerates,
   * and its stack was read back from SRAM3. The cap at 256K that [0.0.4]
   * set was for a HardFault that the SRAM size did not cause. The Renode
   * rig's platform (tests/hardware/renode/stm32f469-ccid.repl.tmpl) maps
   * the upper 64 KiB for the same reason. */
  FLASH : ORIGIN = 0x08000000, LENGTH = 2048K
  RAM : ORIGIN = 0x20000000, LENGTH = 320K
}

/* This is where the call stack will be allocated. */
/* The stack is of the full descending type. */
/* NOTE Do NOT modify _stack_start unless you know what you're doing */
_stack_start = ORIGIN(RAM) + LENGTH(RAM);
