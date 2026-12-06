# ChronoShield RT - QNX target build (x86_64, QNX SDP 8.0)
QNX_SDP ?= $(HOME)/qnx800

CC      = $(QNX_SDP)/host/linux/x86_64/usr/bin/qcc
QCCFLAGS = -Vgcc_ntox86_64 -O2 -Wall -g \
           -I$(QNX_SDP)/target/qnx/usr/include
LDLIBS  = -lm

BINS = cslog sensor controller actuator

all: $(BINS)

cslog: cslog.c cs_common.c csevents.h
	$(CC) $(QCCFLAGS) -o $@ cslog.c cs_common.c $(LDLIBS)

sensor: sensor.c cs_common.c csevents.h
	$(CC) $(QCCFLAGS) -o $@ sensor.c cs_common.c $(LDLIBS)

controller: controller.c cs_common.c csevents.h
	$(CC) $(QCCFLAGS) -o $@ controller.c cs_common.c $(LDLIBS)

actuator: actuator.c cs_common.c csevents.h
	$(CC) $(QCCFLAGS) -o $@ actuator.c cs_common.c $(LDLIBS)

clean:
	rm -f $(BINS) *.o

.PHONY: all clean
