"""MC892 V2.40 board evidence, stock Cortex-A7 slices and read-only NAND input."""
import argparse
from contextlib import ExitStack
import json
import math
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time
import zlib

import inspect_container as upd
from qemu import s1_hle_runner as hle
from s1_rootfs_inspector import SquashFS, elf_metadata
from s1_updater_map import descriptor_table


ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / 'registry/mc892_hw_map.json'
PYTHON = '/home/user/github-project/lumix/s1/.venv/bin/python'
QEMU = Path('/home/user/github-project/lumix/s1/tools/qemu/usr/bin/qemu-system-arm')
PROGRAM = 0x130000
KERNEL = 0xc0008000
KERNEL_DIGEST = 'f6a11cac6f92a813cd4fad67488f941b49fb416eccc494e9a4b4b8f698519c1c'
ANALYSIS_PARTS = ('loader1','loader2','loader3','program','dram_sleep','zboot','dtb',
                  'zimage','rootfs1','rootfs2')
U32 = struct.Struct('<I')


def stock(names=None, firmware=None):
    """Return only selected plaintext, after verifying member, table and component hashes."""
    path = Path(firmware) if firmware else ROOT / 'firmware/S1___V24.zip'
    if firmware is None and not path.exists():
        path = hle.FIRMWARE[1]
    selected = None if names is None else set(names)
    parts, rows = {}, {}
    with ExitStack() as stack:
        data, _ = upd.load(path)
        stack.enter_context(data)
        if upd.sha256(data) != hle.MEMBER_SHA256:
            raise ValueError('unexpected MC892 V2.40 member')
        decode = None
        for name, offset, size, address, flag, digest, iv in descriptor_table(data):
            if selected is not None and name not in selected:
                continue
            with data[offset:offset + size] as chunk:
                if flag == 3:
                    if decode is None:
                        decode = stack.enter_context(upd.decoder(upd.read_key(hle.KEY_FILE)))
                    plain = decode(iv, chunk)
                else:
                    plain = bytes(chunk)
            if upd.sha256(plain) != digest.hex():
                raise ValueError(f'{name}: component digest mismatch')
            parts[name] = plain
            rows[name] = {'p14': address, 'bytes': size, 'sha256': digest.hex()}
    if selected is not None and parts.keys() != selected:
        raise ValueError('missing requested component')
    return parts, rows


def unpack_kernel(zimage):
    if zimage[0x24:0x28] != bytes.fromhex('18286f01'):
        raise ValueError('ARM zImage header')
    dec = zlib.decompressobj(31)
    image = dec.decompress(zimage[zimage.index(b'\x1f\x8b\x08'):], 5187521)
    if not dec.eof or len(image) != 5187520 or upd.sha256(image) != KERNEL_DIGEST:
        raise ValueError('unexpected kernel Image')
    return image


def symbols(image):
    """v3.18 absolute ARM kallsyms. Check every marker, token index and address."""
    addresses, count_at, names = 0x39dac0, 0x3bc100, 0x3bc110
    n, = U32.unpack_from(image, count_at)
    if addresses + n * 4 != count_at:
        raise ValueError('kallsyms count')
    pos = names
    offsets = []
    for i in range(n):
        offsets.append(pos)
        size = image[pos]
        if not size:
            raise ValueError('empty kallsyms name')
        pos += size + 1
    marks = [(o - names) for o in offsets[::256]]
    marker_at = (pos + 15) & ~15
    if list(struct.unpack_from(f'<{len(marks)}I', image, marker_at)) != marks:
        raise ValueError('kallsyms markers')
    token_at = (marker_at + 4 * len(marks) + 15) & ~15
    pos, tokens, index = token_at, [], []
    for _ in range(256):
        index.append(pos - token_at)
        end = image.index(0, pos)
        tokens.append(image[pos:end])
        pos = end + 1
    if list(struct.unpack_from('<256H', image, (pos + 15) & ~15)) != index:
        raise ValueError('kallsyms token index')
    result = {}
    last_address = 0
    for i, off in enumerate(offsets):
        address, = U32.unpack_from(image, addresses + i * 4)
        if not KERNEL <= address or address < last_address:
            raise ValueError('kallsyms address order')
        last_address = address
        name = b''.join(tokens[t] for t in image[off+1:off+1+image[off]])
        result.setdefault(name[1:].decode('ascii'), []).append(address)
    return n, result


def words(data, off, n):
    return list(struct.unpack_from(f'<{n}I', data, off))


def module_info(fs, name):
    data = fs.read_file('/lib/modules/3.18.18/extra/' + name + '.ko')
    sections = {v['name']: v for v in elf_metadata(data)['sections']}
    section = sections['.data']
    table = words(data, section['offset'], section['size'] // 4)
    start = int(name == 'cpu_icsmdrv')
    regions = []
    for pos in range(start, len(table)-2, 3):
        _, phys, size = table[pos:pos+3]
        if not size or size == 0xffffffff:
            break
        regions.append([phys, size])
    # These two relocatable objects link .rel.init.text against .symtab / .strtab.
    rel, sym, strings = (sections[s] for s in ('.rel.init.text','.symtab','.strtab'))
    calls = {}
    for pos in range(rel['offset'],rel['offset']+rel['size'],8):
        at, info = struct.unpack_from('<II',data,pos)
        if info & 255 != 28:  # R_ARM_CALL
            continue
        key = U32.unpack_from(data,sym['offset']+16*(info>>8))[0]+strings['offset']
        label = data[key:data.index(0,key)].decode()
        if label:
            calls[hex(at)] = label
    return {'sha256': upd.sha256(data), 'data_file_offset': section['offset'],
            'init_call_relocations':calls,
            'ioremap_ranges': regions, 'init_text_offset': sections['.init.text']['offset']}


def linux_evidence(parts):
    image = unpack_kernel(parts['zimage'])
    count, syms = symbols(image)
    desc = 0x4adc68
    record = words(image, desc, 26)
    compat_ptr, end = words(image, record[3] - KERNEL, 2)
    compat = image[compat_ptr-KERNEL:image.index(0, compat_ptr-KERNEL)].decode()
    if (record[0] != 0xffffffff or end or compat != 'panasonic,pvc03v'
            or record[18:20] != [syms['pvc_map_io'][0], syms['pvc_init_early'][0]]):
        raise ValueError('machine_desc inconsistent with kallsyms')
    tree = hle.parse_dtb(parts['dtb'])['nodes']
    fs = SquashFS(parts['rootfs1'])
    interesting = ['pvc_map_io', 'pvc_init_early', 'sp804_read','sp804_timer_interrupt',
                   'sp804_set_mode','sp804_of_init','gic_of_init','gic_init_bases',
                   'sp804_set_next_event','gic_handle_irq','gic_eoi_irq','gic_mask_irq',
                   'gic_unmask_irq','gic_cpu_init','gic_irq_domain_xlate',
                   'mtd_slram_setup','init_slram','slram_read','slram_write',
                   'start_kernel','mount_block_root','run_init_process']
    mappings = [words(image, 0x4af110+i*16, 4) for i in range(3)]
    return {'bytes': len(image), 'sha256': upd.sha256(image), 'symbol_count': count,
            'machine_desc_va': KERNEL + desc, 'dt_compat_array_va': record[3],
            'compatible': compat, 'symbols': {n: syms[n] for n in interesting},
            'map_descriptors_va_pfn_length_type': mappings,
            'uart_named_symbols': sorted(n for n in syms if 'pl011' in n or 'uart' in n),
            'chosen': tree['/chosen']['bootargs'][0],
            'memory': [r for node in tree.values() if node.get('device_type') == ['memory']
                       for r in node['reg']],
            'peripherals': {k:v for k,v in tree.items() if any(
                k.startswith(prefix) for prefix in ('/timer@','/uart@','/interrupt-controller',
                                                      '/clocks/','/cpus/','/pcie0@'))},
            'rootfs': {n: {'bytes_used': struct.unpack_from('<Q',parts[n],40)[0],
                           'inodes': U32.unpack_from(parts[n],4)[0],
                           'compression': struct.unpack_from('<H',parts[n],20)[0]}
                       for n in ('rootfs1','rootfs2')},
            'modules': {n:module_info(fs,n) for n in ('cpu_iccdrv','cpu_icsmdrv')}}


def disassemble(data, mode, base=0, start=None, stop=None, output=None):
    """Disassemble the complete requested interval, including zero-filled regions."""
    args = ['arm-none-eabi-objdump','-D','-z','-b','binary','-m','arm',
            '--adjust-vma='+hex(base)]
    if mode == 'thumb':
        args.extend(['-M','force-thumb'])
    if start is not None:
        args.append('--start-address='+hex(start))
    if stop is not None:
        args.append('--stop-address='+hex(stop))
    fd = os.memfd_create('mc892-disassembly')
    with os.fdopen(fd,'wb') as buf:
        buf.write(data)
        buf.flush()
        subprocess.run([*args,f'/proc/self/fd/{fd}'],pass_fds=(fd,),
                       stdout=output,check=True)


def check_registry(parts, path=REGISTRY):
    registry = json.loads(path.read_text())
    blobs = dict(parts, kernel=unpack_kernel(parts['zimage']))
    fs = SquashFS(parts['rootfs1'])
    for module in ('cpu_iccdrv','cpu_icsmdrv'):
        blobs[module] = fs.read_file('/lib/modules/3.18.18/extra/'+module+'.ko')
    if registry['member_sha256'] != hle.MEMBER_SHA256:
        raise ValueError('registry sample identity')
    for item in registry['anchors']:
        base = int(registry['address_bases'].get(item['component'],'0'),16)
        offset = int(item['address'],16) - base
        expected = bytes.fromhex(item['expected'])
        if not expected or offset < 0 or blobs[item['component']][offset:offset+len(expected)] != expected:
            raise ValueError(f"source evidence mismatch at {item['component']} {item['address']}")
    for kind,stage,cpu,guest_pc,target,width,count,encoding,assembly in registry['cold_trace_rows']:
        pc = int(guest_pc,16)
        offset = pc
        if 0x70029d00 <= pc < 0x70029e94:
            offset = pc-0x70029d00+0x6ac
        elif 0x7b100000 <= pc < 0x7b108000:
            offset = pc-0x7b100000+0x1800
        code = bytes.fromhex(encoding)
        if not assembly or len(code) not in (2,4) or blobs[f'loader{stage}'][offset:offset+len(code)] != code:
            raise ValueError(f'guest instruction differs from stock at {guest_pc}')
    return len(registry['anchors'])


def program_tables(data):
    def read(address, size):
        return words(data,address-PROGRAM,size)
    gic = read(0xd183e8, 0x72)
    channels = read(0xdee998,26)
    logical = read(0xdeea00,26)
    return {'timers': [{'channel':ch,'base':base,'rtos_id':irq,'intid':gic[irq]}
                       for ch,(base,irq) in enumerate(zip(channels,logical))],
            'uart_bases':read(0xdce5c0,5),'ssp_bases':read(0xddc010,7),
            'i2c_bases':read(0xdeeea0,5),'sgi2_intid':gic[2]}


def scenario(name, parts, work, exe, intervals, entry, boundary, setup, capture,
             expectation, pcs, timeout, ram='32M', inputs=()):
    """The endpoint lies outside every stock interval. Observe guest output in a fresh process."""
    images = []
    sources = []
    for i, (part, begin, end, address) in enumerate(intervals):
        raw = parts[part][begin:end]
        if len(raw) != end - begin or address < boundary+8 and boundary < address+len(raw):
            raise ValueError('invalid slice interval or observer overlaps stock instructions')
        sources.append({'part':part, 'offset':begin,'bytes':len(raw),'address':address,
                        'sha256':upd.sha256(raw)})
        images.append((f'part{i}.raw',address,raw))
    # Two out-of-slice instructions / words redirect fallthrough into the observer.
    stub = struct.pack('<II', 0xe51ff004, 0x20004)
    images += [('boundary.raw', boundary, stub), *inputs]
    for filename, _, raw in images:
        (work/filename).write_bytes(raw)
    asm = f""".syntax unified
.cpu cortex-a7
.arm
.global _start
_start:
    b setup
observe:
{capture}
{hle.write_result(expectation[0],len(expectation[1]))}
.balign 4
setup:
{setup}
    ldr pc, ={entry:#x}
"""
    options = dict(cwd=work,env={**os.environ,'TMPDIR':str(work)},stdin=subprocess.DEVNULL,
                   capture_output=True,check=True)
    raw = hle._guest(exe,options,asm,0x20000,ram,[(n,a) for n,a,_ in images],pcs,timeout)
    if raw != expectation[1]:
        raise ValueError(f'{name}: guest output mismatch ({len(raw)} bytes)')
    return {'status':'QEMU_VERIFIED','sources':sources,'observed_bytes':len(raw),
            'result_sha256':upd.sha256(raw),'translated_pcs':list(pcs)}


def verify(parts, exe=None, timeout=35):
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('positive finite timeout required')
    exe = Path(exe) if exe else (QEMU if QEMU.is_file() else hle.find_qemu())
    version = subprocess.check_output([exe,'--version'],timeout=timeout,text=True).splitlines()[0]
    if not version.startswith('QEMU emulator version '):
        raise ValueError('QEMU version banner')
    seal = bytes.fromhex('7ea15cc3')
    ref = seal + parts['loader3'][0x98b0:0x98f8] + bytes(0x1100) + seal
    with tempfile.TemporaryDirectory(prefix='mc892-slices-') as d:
        work = Path(d)
        reloc = scenario('loader3_relocate',parts,work,exe,[
            ('loader3',0x114,0x19c,0x114),('loader3',0x480,0x494,0x480),
            ('loader3',0x98b0,0x98f8,0x98b0)],0x114,0x19c,'','',(0xcffc,ref),
            [0x114,0x134,0x154,0x174,0x19c],timeout,
            inputs=[('dirty.raw',0xcffc,seal+b'\xa5'*(len(ref)-8)+seal)])
        stack_modes = (0x1f,0x13,0x12,0x11)
        capture = '    ldr r6, =0x10000\n' + '\n'.join(
            f'    cps #{m}\n    str sp, [r6], #4' for m in stack_modes) + '\n    cps #0x13'
        stacks = struct.pack('<4I',0x44f17f0,0x44f57f0,0x44f97f0,0x44f97f0)
        banked = scenario('program_mode_stacks',parts,work,exe,[
            ('program',4,0x5c,PROGRAM+4),('program',0x7c,0x88,PROGRAM+0x7c),
            ('program',0x5a2d58,0x5a2d6c,0x6d2d58)],PROGRAM+4,0x13005c,
            '    cps #0x13',capture,(0x10000,stacks),
            [PROGRAM+4,0x130020,0x130058,0x6d2d58,0x6d2d68],timeout)
        capture = """    ldr r6, =0x10000
    stmia r6!, {r3,r4,r7,r8}
    ldr r0, =0x82000000
    ldr r1, [r0]
    str r1, [r6]"""
        handoff = struct.pack('<5I',0x82008000,0x82008000,3,0x83fff000,3)
        boot = scenario('zboot_to_zimage',parts,work,exe,[
            ('zboot',0x4c,0x70,0x8000004c),('zboot',0x15c,0x164,0x8000015c),
            ('zimage',0,0xa4,0x83c00000),('zimage',0x3020,0x3064,0x83c03020)],
            0x8000004c,0x83c000a4,'    cps #0x13\n    mov r1, #3',capture,
            (0x10000,handoff),[0x80000054,0x8000006c,0x83c00000,0x83c03020,0x83c000a0],
            timeout,ram='2112M')
    return {'version':version,'machine':'none','cpu':'cortex-a7','vcpus':1,
            'scenarios':{'loader3_relocate':reloc,'program_mode_stacks':banked,
                         'zboot_to_zimage':boot}}


LINUX_LOADS = (
    ('zboot', 0x80000000, 0x800), ('zimage', 0x83c00000, 0x280000),
    ('dtb', 0x83fff000, 0x1000), ('rootfs1', 0x80400000, 0x300000),
    ('rootfs2', 0x80700000, 0xa00000),
)
TRACE_HEADER = 'kind\tstage\tcpu\tpc\ttarget_or_pa\tbytes\tcount\tencoding\tassembly'


def board_run(exe, parts, nand=None, timeout=40, audit=None, power_off=False):
    """Cold reset with NAND, or independently exercise stock Linux entry on core 3."""
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('positive finite timeout required')
    cold = nand is not None
    if power_off and not cold:
        raise ValueError('power-off fixture requires a NAND image')
    targets = ([0x130004,0x370] if cold else
               [0x80000000,0x83c00000,0x82008000,0xc0499898,0xc049fa60,
                0xc049a054,0xc0008788,0xc0374a90])
    sleep_path = (0x384ae4,0x384c76,0x70028038)
    if power_off:
        targets.extend(sleep_path)
    pattern = re.compile(r'^Trace (\d+): .*?\[[\da-f]+/([\da-f]+)/')
    with tempfile.TemporaryDirectory(prefix='mc892-board-') as directory, ExitStack() as stack:
        work = Path(directory)
        log = work/'blocks'
        args = [str(Path(exe).resolve()),'-M','mc892,power-off=on' if power_off else 'mc892',
                '-smp','4','-accel','tcg,thread=single','-S',
                '-nodefaults','-display','none','-serial','none','-monitor','none','-qmp','stdio',
                '-d','exec,nochain','-dfilter',','.join(f'{a:#x}+4' for a in targets),'-D',str(log)]
        if audit:
            if not cold or os.path.lexists(audit):
                raise ValueError('audit requires cold reset and a fresh output path')
            args.extend(['-plugin',str(Path(exe).resolve().with_name('mc892-audit.so'))])
        fds = []
        def load_memory(data, address):
            fd = os.memfd_create('mc892-fixture')
            buf = stack.enter_context(os.fdopen(fd,'wb'))
            buf.write(data)
            buf.flush()
            fds.append(fd)
            args.extend(['-device',f'loader,file=/proc/self/fd/{fd},addr={address:#x},force-raw=on'])
        if cold:
            args.extend(['-bios',str(Path(nand).resolve())])
        else:
            load_memory(bytes.fromhex('feffffea'),0x60000)
            for i in range(3):
                args.extend(['-device',f'loader,addr=0x60000,cpu-num={i}'])
            for n,a,size in LINUX_LOADS:
                load_memory(parts[n][:size],a)
            args.extend(['-device','loader,addr=0x80000000,cpu-num=3'])
        host, guest = socket.socketpair()
        stack.callback(host.close)
        stack.callback(guest.close)
        host.settimeout(timeout)
        err = stack.enter_context((work/'stderr').open('w+b'))
        proc = subprocess.Popen(args,stdin=guest,stdout=guest,stderr=err,pass_fds=fds,
                                cwd=work)
        try:
            guest.close()
            io = stack.enter_context(host.makefile('rwb',buffering=0))
            def receive():
                line = io.readline()
                if not line:
                    err.seek(0)
                    raise RuntimeError(err.read(4096).decode(errors='replace'))
                return json.loads(line)
            def command(name, **arguments):
                io.write(json.dumps(dict(execute=name,arguments=arguments)).encode()+b'\n')
                while True:
                    reply = receive()
                    if 'error' in reply:
                        raise RuntimeError(str(reply['error']))
                    if 'return' in reply:
                        return reply['return']
            if 'QMP' not in receive():
                raise ValueError('missing QMP greeting')
            command('qmp_capabilities')
            version = command('query-version')['qemu']
            command('cont')
            end = time.monotonic()+timeout
            seen = {a:set() for a in targets}
            with log.open() as stream:
                while time.monotonic() < end:
                    for line in stream.readlines():
                        hit = pattern.match(line)
                        if hit and int(hit[2],16) in seen:
                            seen[int(hit[2],16)].add(int(hit[1]))
                    ready = (seen[0x130004] == {0,1,2} and 3 in seen[0x370] if cold else
                             all(seen[a] == {3} for a in targets[:-1]))
                    if not cold and seen[0xc0374a90]:
                        raise RuntimeError('Linux entered panic')
                    if ready and (not power_off or all(0 in seen[a] for a in sleep_path)):
                        break
                    time.sleep(.1)
                else:
                    raise TimeoutError(f'board checkpoints {seen}')
            command('stop')
            def read_ram(addr,size):
                path = work/f'ram-{addr:x}'
                msg = command('human-monitor-command', **{'command-line':
                              f'pmemsave {addr:#x} {size:#x} "{path}"'})
                if msg:
                    raise RuntimeError(msg)
                data = path.read_bytes()
                if len(data) != size:
                    raise ValueError('truncated RAM readback')
                return data
            if cold:
                mailbox = command('human-monitor-command', **{'command-line':'xp /1wx 0x80008000'})
                if not mailbox.rstrip().endswith('0xffffffff'):
                    raise ValueError('CPU3 has not published its waiting sentinel')
                program = read_ram(PROGRAM,len(parts['program']))
                if program != parts['program']:
                    raise ValueError('cold NAND program readback differs from stock')
                evidence = {'program_bytes':len(program),'sha256':upd.sha256(program),
                            'cpu3_wait_mailbox':{'address':'0x80008000','value':'0xffffffff'}}
                if power_off:
                    copied = read_ram(0x70028000,len(parts['dram_sleep']))
                    if copied != parts['dram_sleep']:
                        raise ValueError('dram_sleep SRAM readback differs from stock')
                    evidence['dram_sleep'] = {'sram':'0x70028000','bytes':len(copied),
                                              'sha256':upd.sha256(copied)}
            else:
                log_data = read_ram(0x824f0000,0x20000)
                mounted = b'VFS: Mounted root (squashfs filesystem) readonly on device 31:0.'
                if mounted not in log_data:
                    raise ValueError('missing runtime root mount record')
                evidence = {'printk':mounted.decode(),'init_entry':'0xc0008788',
                            'preloads':[{'component':n,'phys':hex(a),'bytes':size,
                                         'sha256':upd.sha256(parts[n][:size])} for n,a,size in LINUX_LOADS]}
            command('quit')
            proc.wait(timeout=timeout)
            if audit:
                raw = (work/'mc892-audit.tsv').read_text().splitlines()
                if {row.split('\t')[0] for row in raw} != {'B','R','W'}:
                    raise ValueError('incomplete TCG audit')
                with Path(audit).open('x') as out:
                    out.write(TRACE_HEADER+'\n')
                    out.writelines(line+'\n' for line in sorted(raw))
            mode = 'nand-power-off' if power_off else ('nand-cold' if cold else 'cpu3-preloaded')
            return {'mode':mode, 'version':version,
                    'executed':{hex(a):sorted(c) for a,c in seen.items()},
                    'evidence':evidence}
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['inspect','verify','disasm','board','linux'])
    parser.add_argument('--firmware',type=Path)
    parser.add_argument('--qemu',type=Path)
    parser.add_argument('--timeout',type=float,default=35)
    parser.add_argument('--nand',type=Path)
    parser.add_argument('--audit-out',type=Path)
    parser.add_argument('--power-off',action='store_true',help='verify the NAND to SRAM dram_sleep path')
    parser.add_argument('--component',choices=ANALYSIS_PARTS+('kernel',))
    parser.add_argument('--isa',choices=('arm','thumb'),default='arm')
    parser.add_argument('--start',type=lambda x:int(x,0))
    parser.add_argument('--stop',type=lambda x:int(x,0))
    opt = parser.parse_args()
    names = ANALYSIS_PARTS
    if opt.action == 'verify':
        names = ('loader3','program','zboot','zimage')
    if opt.action == 'disasm':
        if not opt.component:
            parser.error('disasm requires --component')
        names = ['zimage' if opt.component=='kernel' else opt.component]
    parts, rows = stock(names,opt.firmware)
    if opt.action == 'inspect':
        result = {'sample':hle.MEMBER_SHA256,'parts':rows,'linux':linux_evidence(parts),
                  'program':program_tables(parts['program']),'verified_anchors':check_registry(parts)}
    elif opt.action == 'verify':
        result = verify(parts,opt.qemu,opt.timeout)
    elif opt.action == 'disasm':
        data = unpack_kernel(parts['zimage']) if opt.component == 'kernel' else parts[opt.component]
        base = {'program':PROGRAM,'kernel':KERNEL,'zboot':0x80000000}.get(opt.component,0)
        disassemble(data,opt.isa,base,opt.start,opt.stop,sys.stdout)
        return
    else:
        if not opt.qemu or (opt.action=='board') != bool(opt.nand):
            parser.error('provide --qemu for this machine and --nand only for board')
        result = board_run(opt.qemu,parts,opt.nand,opt.timeout,opt.audit_out,opt.power_off)
    print(json.dumps(result,indent=2))


if __name__ == '__main__':
    main()
