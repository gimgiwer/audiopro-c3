# C3 beat tap

The optional c3tap PCM copies samples unchanged and sends only 12-byte, LED-only DBAT v1 vectors to a local Unix datagram socket at /tmp/c3-dbat/frames. It does not open a LAN socket or write audio to a file. There is no receiver or network relay in this plugin. A missing socket or full queue drops the latest vector, with no retry from the PCM callback.

## Build and configure an isolated test

Build using the same OpenWrt SDK as c3eq. Naming the output libasound_module_pcm_c3tap.so selects the dbat-tap feature:

    OPENWRT_BUILDROOT=/path/to/sdk tools/build_c3eq_rust.sh /staging/libasound_module_pcm_c3tap.so

No existing PCM is changed. Give the candidate its own PCM name and set no resampler or buffer in the tap itself. One example for a test instance using the current Music Assistant path:

    pcm.c3_squeeze_beats {
        type c3tap
        slave.pcm "squeeze_in"
    }

The renderer must be able to open S32_LE stereo at 44.1 or 48 kHz. Unsupported rates or channel layouts stay transparent and send no features. Test one renderer at a time; each PCM instance has its own detector and sequence. A relay should bind the socket in a directory restricted to the renderer's user and send only the received features to the intended light. Stop forwarding when the hardware input leaves Wi-Fi; the tap above the faders cannot tell whether the amplifier is muted.

## What this can see

On this firmware the Music Assistant renderer feeds squeeze_in, the Slimproto and Master levels, then dmix and the I2S playback device. Other Wi-Fi renderers have their own PCM names and can be evaluated separately. There is one playback PCM and no capture PCM on the current kernel and PCM5102A card. The stock notes show an I2S external-loopback register and a historical software fallback. Neither proves how AUX or Bluetooth are wired on the running board or exposes those signals to this plugin.

The tap is upstream of the playback buffers. UDP arrival time is not a measurement of when the speaker makes sound. Check real board CPU load, XRUN counters and light timing before using it with normal playback.
