// CardPins: a GPIO sink for the ccid-firmware Renode rig in card mode
// (tests/hardware/renode/run_f469_usbip.py --card). The firmware drives RST
// (PG10, low = asserted) and PWR (PC5, low = VCC on) as outputs; GPIO ports
// take no monitor hooks (no AddAfterWrite*Hook on a GPIOPort), so this
// peripheral is CONNECTED to those pins and logs every level change as
// `CARDPIN n = v #seq` (machine log -> stdout -> tailed by iso7816_card.py).
//   cardpins: Miscellaneous.CardPins @ gpioPortG 10      (local 0 = PWR / PC5)
//   gpioPortG: 10 -> cardpins@1                         (local 1 = RST / PG10)
// The trailing #seq makes consecutive lines distinct by construction: Renode
// collapses consecutive IDENTICAL log entries (see card-hooks.resc.tmpl).
// Proven on the bench 2026-12-03 (the card probe's card_pins.cs).
using Antmicro.Renode.Core;
using Antmicro.Renode.Logging;

namespace Antmicro.Renode.Peripherals.Miscellaneous
{
    public class CardPins : IGPIOReceiver
    {
        public CardPins(IMachine machine)
        {
            this.machine = machine;
        }

        public void Reset()
        {
        }

        public void OnGPIO(int number, bool value)
        {
            // local 0 = PC5 PWR (high = VCC OFF), local 1 = PG10 RST (high = released)
            this.Log(LogLevel.Info, "CARDPIN {0} = {1} #{2}", number, value ? 1 : 0, ++events);
        }

        private readonly IMachine machine;
        private uint events;
    }
}
