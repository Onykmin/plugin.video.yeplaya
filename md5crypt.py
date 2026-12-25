#########################################################
# md5crypt.py
#
# 0423.2000 by michal wallace http://www.sabren.com/
# based on perl's Crypt::PasswdMD5 by Luis Munoz (lem@cantv.net)
# based on /usr/src/libcrypt/crypt.c from FreeBSD 2.2.5-RELEASE
#
# MANY THANKS TO
#
#  Carey Evans - http://home.clear.net.nz/pages/c.evans/
#  Dennis Marti - http://users.starpower.net/marti1/
#
#  For the patches that got this thing working!
#
#########################################################
"""MD5-based crypt() ($1$), compatible with `openssl passwd -1`.

Based on the implementation found on FreeBSD 2.2.[56]-RELEASE, which
contains the following license:

 "THE BEER-WARE LICENSE" (Revision 42):
 <phk@login.dknet.dk> wrote this file.  As long as you retain this notice you
 can do whatever you want with this stuff. If we meet some day, and you think
 this stuff is worth it, you can buy me a beer in return.   Poul-Henning Kamp
"""

import hashlib

MAGIC = b'$1$'
ITOA64 = "./0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


def _to64(value, length):
    chars = []
    for _ in range(length):
        chars.append(ITOA64[value & 0x3f])
        value >>= 6
    return ''.join(chars)


def md5crypt(pw, salt):
    """Hash password bytes with salt bytes; returns the "$1$salt$hash" string."""
    salt = salt.split(b'$', 1)[0][:8]

    ctx = pw + MAGIC + salt
    final = hashlib.md5(pw + salt + pw).digest()
    for remaining in range(len(pw), 0, -16):
        ctx += final[:min(remaining, 16)]

    i = len(pw)
    while i:
        # The first BYTE of the password (slicing keeps non-ASCII to one byte).
        ctx += b'\0' if i & 1 else pw[:1]
        i >>= 1
    final = hashlib.md5(ctx).digest()

    # Deliberate slow-down rounds from the original algorithm.
    for i in range(1000):
        ctx = pw if i & 1 else final
        if i % 3:
            ctx += salt
        if i % 7:
            ctx += pw
        ctx += final if i & 1 else pw
        final = hashlib.md5(ctx).digest()

    passwd = ''.join(
        _to64(final[a] << 16 | final[b] << 8 | final[c], 4)
        for a, b, c in ((0, 6, 12), (1, 7, 13), (2, 8, 14), (3, 9, 15), (4, 10, 5)))
    passwd += _to64(final[11], 2)
    return (MAGIC + salt).decode('utf-8') + '$' + passwd
