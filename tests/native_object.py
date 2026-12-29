"""Independent native object contract inspection for generated shader data."""
import struct


def c_string(blob, offset):
    return blob[offset:blob.index(b"\0", offset)]


def read_object(blob, symbol, kind):
    symbol = symbol.encode("ascii")
    if kind == "coff":
        machine, count, timestamp, sym_offset, symbols, optional, flags = struct.unpack_from("<HHIIIHH", blob)
        assert (machine, count, timestamp, symbols, optional, flags) == (0x8664, 1, 0, 1, 0, 0)
        name, vsize, vaddr, size, offset, reloc, line, nreloc, nline, characteristics = struct.unpack_from("<8sIIIIIIHHI", blob, 20)
        assert name.rstrip(b"\0") == b".rdata" and offset == 60
        assert (vsize, vaddr, reloc, line, nreloc, nline) == (0, 0, 0, 0, 0, 0)
        assert characteristics == 0x40100040
        assert sym_offset >= offset + size and not any(blob[offset + size:sym_offset])
        long_name, string_offset, value, section, type_, storage, aux = struct.unpack_from("<IIIhHBB", blob, sym_offset)
        assert (long_name, value, section, type_, storage, aux) == (0, 0, 1, 0, 2, 0)
        strings = sym_offset + 18
        string_size, = struct.unpack_from("<I", blob, strings)
        assert string_offset == 4 and string_size == 4 + len(symbol) + 1
        assert strings + string_size == len(blob)
        assert c_string(blob, strings + string_offset) == symbol
        return blob[offset:offset + size]

    assert kind == "elf"
    ident, type_, machine, version, entry, program, sections, flags, ehsize, phsize, phnum, shsize, shnum, shstrndx = struct.unpack_from("<16sHHIQQQIHHHHHH", blob)
    assert ident == b"\x7fELF\x02\x01\x01" + b"\0" * 9
    assert (type_, machine, version, entry, program, flags) == (1, 62, 1, 0, 0, 0)
    assert (ehsize, phsize, phnum, shsize, shnum, shstrndx) == (64, 0, 0, 64, 6, 4)
    assert sections % 8 == 0 and sections + shsize * shnum == len(blob)
    headers = [struct.unpack_from("<IIQQQQIIQQ", blob, sections + i * shsize) for i in range(shnum)]
    assert not any(headers[0])
    names = headers[shstrndx][4]
    assert [c_string(blob, names + header[0]) for header in headers] == [b"", b".rodata", b".symtab", b".strtab", b".shstrtab", b".note.GNU-stack"]
    _, section_type, section_flags, address, offset, size, link, info, alignment, entsize = headers[1]
    assert (section_type, section_flags, address, offset, link, info, alignment, entsize) == (1, 2, 0, 64, 0, 0, 1, 0)
    _, section_type, section_flags, address, sym_offset, sym_size, link, info, alignment, entsize = headers[2]
    assert (section_type, section_flags, address, sym_size, link, info, alignment, entsize) == (2, 0, 0, 48, 3, 1, 8, 24)
    assert sym_offset % 8 == 0 and not any(blob[sym_offset:sym_offset + 24])
    name, info, other, section, value, symbol_size = struct.unpack_from("<IBBHQQ", blob, sym_offset + 24)
    assert (name, info, other, section, value, symbol_size) == (1, 17, 0, 1, 0, size)
    assert c_string(blob, headers[3][4] + name) == symbol
    assert headers[5][1:] == (1, 0, 0, 0, 0, 0, 0, 1, 0)
    return blob[offset:offset + size]
