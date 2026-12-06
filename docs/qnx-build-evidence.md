# QNX 8.0 build and boot evidence (emulation, no timing results)

Built with qcc from QNX SDP 8.0 (-Vgcc_ntox86_64). Output of file(1) on the four binaries:
```
cslog:      ELF 64-bit LSB pie executable, x86-64, version 1 (SYSV), dynamically linked, interpreter /usr/lib/ldqnx-64.so.2, BuildID[md5/uuid]=b77c5639725bc1cacfee63770f0b4850, with debug_info, not stripped
sensor:     ELF 64-bit LSB pie executable, x86-64, version 1 (SYSV), dynamically linked, interpreter /usr/lib/ldqnx-64.so.2, BuildID[md5/uuid]=145a85859463e4dba80d47fb5157559e, with debug_info, not stripped
controller: ELF 64-bit LSB pie executable, x86-64, version 1 (SYSV), dynamically linked, interpreter /usr/lib/ldqnx-64.so.2, BuildID[md5/uuid]=4a04587aa9fa1945283414a03139fb45, with debug_info, not stripped
actuator:   ELF 64-bit LSB pie executable, x86-64, version 1 (SYSV), dynamically linked, interpreter /usr/lib/ldqnx-64.so.2, BuildID[md5/uuid]=9befae0a1eedff5672f48411a76249f2, with debug_info, not stripped
```

Boot of the mkqnximage image under QEMU (1 vCPU), serial output, then event kinds only. All time values are removed. Run: priority_inversion.
```
non UEFI or UEFI+CSM boot
ACPI table not found (0x4746434d)
System behaves poorly without PCID support.
overriding mask for controller 2, vector_base 0
---> Starting slogger2
---> Starting PCI Services
---> Starting fsevmgr
# ---> Starting devb
---> Mounting file systems
Path=0 - Intel 82371SB
 target=0 lun=0     Direct-Access(0) -          QEMU HARDDISK    Rev: 2.5+
Path=1 - Intel 82371SB
 target=0 lun=0            CD-ROM(5) - QEMU     QEMU DVD-ROM     Rev: 2.5+
---> Mounting file systems
---> Starting Networking
if_up: tries exhausted
ifconfig: interface vtnet0 does not exist
no valid interfaces found
---> Starting sshd
---> Starting misc
CS_BEGIN priority_inversion jobs=200 fault=100..130
CS_END priority_inversion
CS_ALL_DONE
Process count:22
Startup complete
QNX chronoshield 8.0.0 2026/10/30-09:10:05EDT x86pc x86_64
event counts by (kind, src):
  ('config', 'sensor') 1
  ('fault', 'logger') 3
  ('heartbeat', 'actuator') 20
  ('heartbeat', 'controller') 20
  ('heartbeat', 'sensor') 20
  ('hello', 'logger') 1
  ('ipc', 'controller') 200
  ('ipc', 'sensor') 200
  ('job', 'actuator') 200
  ('job', 'controller') 200
  ('job', 'sensor') 200
  ('span', 'sensor') 256
  ('state', 'actuator') 1
  ('state', 'controller') 1
  ('state', 'sensor') 1
```
