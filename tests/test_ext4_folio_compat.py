#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise the real mballoc helpers against the 6.1 NULL-returning folio API.

This host harness checks control flow and reference/lock cleanup; it does not
replace filesystem or device testing. FLOURITE_TEST_MBALLOC_REVISION can select
an older Git revision to demonstrate the pre-fix crash.
"""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


STUBS = r'''
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#define PAGE_SIZE 4096
#define FGP_ACCESSED 1
#define FGP_LOCK 2
#define FGP_CREAT 4
#ifndef EFSCORRUPTED
#define EFSCORRUPTED 117
#endif
#define noinline_for_stack
#define unlikely(x) (x)
#define might_sleep() ((void)0)
#define mb_debug(...) ((void)0)
#define BUG_ON(x) assert(!(x))
#define WARN_RATELIMIT(x, ...) (x)
#define IS_ERR(x) ((uintptr_t)(x) >= (uintptr_t)-4095)
#define IS_ERR_OR_NULL(x) (!(x) || IS_ERR(x))
#define PTR_ERR(x) ((int)(intptr_t)(x))
typedef unsigned int ext4_group_t;
typedef unsigned int gfp_t;
struct address_space { int unused; } mapping, other_mapping;
struct inode { struct address_space *i_mapping; } inode;
struct ext4_sb_info { struct inode *s_buddy_cache; } test_sbi;
struct super_block {
    unsigned long s_blocksize;
    unsigned char s_blocksize_bits;
};
struct ext4_group_info { int need_init; } group_info;
struct folio;
struct page { struct folio *owner; };
struct folio {
    struct page page;
    struct address_space *mapping;
    int uptodate, locked, refs, puts;
    char bytes[PAGE_SIZE];
};
struct ext4_buddy {
    struct folio *bd_bitmap_folio, *bd_buddy_folio;
    void *bd_bitmap, *bd_buddy;
    struct ext4_group_info *bd_info;
    struct super_block *bd_sb;
    ext4_group_t bd_group;
    unsigned char bd_blkbits;
};
static struct folio folios[2], *queue[8];
static int queued, consumed, cache_calls, cache_error, missing_group;
#define EXT4_SB(sb) (&test_sbi)
#define EXT4_MB_GRP_NEED_INIT(grp) ((grp)->need_init)
static struct ext4_group_info *ext4_get_group_info(
        struct super_block *sb, ext4_group_t group) {
    return missing_group ? NULL : &group_info;
}
static struct folio *__filemap_get_folio(struct address_space *map,
        unsigned long index, int flags, gfp_t gfp) {
    assert(map == &mapping && consumed < queued);
    struct folio *f = queue[consumed++];
    if (f) { f->refs++; if (flags & FGP_LOCK) f->locked = 1; }
    return f;
}
static int folio_test_uptodate(struct folio *f) { assert(f); return f->uptodate; }
static int folio_test_locked(struct folio *f) { assert(f); return f->locked; }
static void folio_put(struct folio *f) {
    assert(f && f->refs > 0); f->refs--; f->puts++;
}
static void folio_unlock(struct folio *f) { assert(f && f->locked); f->locked = 0; }
static void *folio_address(struct folio *f) { assert(f); return f->bytes; }
static int ext4_mb_init_cache(struct page *p, char *incore, gfp_t gfp) {
    cache_calls++;
    if (!cache_error) p->owner->uptodate = 1;
    return cache_error;
}
static int ext4_mb_init_group(struct super_block *sb, ext4_group_t g, gfp_t gfp) {
    assert(!"unexpected group initialization in harness"); return -EIO;
}
static void mb_cmp_bitmaps(struct ext4_buddy *b, void *bitmap) { }
static void reset(void) {
    memset(folios, 0, sizeof(folios)); memset(queue, 0, sizeof(queue));
    queued = consumed = cache_calls = cache_error = missing_group = 0;
    group_info.need_init = 0;
    inode.i_mapping = &mapping; test_sbi.s_buddy_cache = &inode;
    for (int i = 0; i < 2; i++) {
        folios[i].page.owner = &folios[i]; folios[i].mapping = &mapping;
    }
}
static void push(struct folio *f) { assert(queued < 8); queue[queued++] = f; }
'''

CASES = r'''
int main(void) {
    struct super_block sb = {4096, 12};
    struct ext4_buddy b;
    struct folio *a = &folios[0], *c = &folios[1];

    reset(); push(NULL); push(a); push(NULL); push(c);
    assert(ext4_mb_load_buddy_gfp(&sb, 0, &b, 0) == 0);
    assert(cache_calls == 2 && consumed == 4 && a->refs == 1 && c->refs == 1);
    assert(!a->locked && !c->locked && b.bd_bitmap_folio == a && b.bd_buddy_folio == c);

    reset(); push(NULL); push(NULL);
    assert(ext4_mb_load_buddy_gfp(&sb, 0, &b, 0) == -ENOMEM);
    assert(consumed == 2 && !b.bd_bitmap && !b.bd_buddy);

    reset(); a->uptodate = 1; push(a); push(NULL); push(NULL);
    assert(ext4_mb_load_buddy_gfp(&sb, 0, &b, 0) == -ENOMEM);
    assert(a->refs == 0 && a->puts == 1 && !b.bd_bitmap && !b.bd_buddy);

    reset(); a->uptodate = c->uptodate = 1; push(a); push(c);
    assert(ext4_mb_load_buddy_gfp(&sb, 0, &b, 0) == 0);
    assert(cache_calls == 0 && consumed == 2 && a->refs == 1 && c->refs == 1);

    reset(); a->uptodate = c->uptodate = a->locked = 1; push(a); push(a); push(c);
    assert(ext4_mb_load_buddy_gfp(&sb, 0, &b, 0) == 0);
    assert(a->puts == 1 && a->refs == 1 && !a->locked);

    reset(); c->uptodate = 1; push(a); push(a); push(c);
    assert(ext4_mb_load_buddy_gfp(&sb, 0, &b, 0) == 0);
    assert(cache_calls == 1 && a->puts == 1 && a->refs == 1 && !a->locked);

    reset(); a->mapping = &other_mapping; push(NULL); push(a);
    assert(ext4_mb_load_buddy_gfp(&sb, 0, &b, 0) == -EINVAL);
    assert(a->refs == 0 && a->puts == 1 && !a->locked);

    reset(); cache_error = -EIO; push(NULL); push(a);
    assert(ext4_mb_load_buddy_gfp(&sb, 0, &b, 0) == -EIO);
    assert(a->refs == 0 && a->puts == 1 && !a->locked);

    reset(); push(NULL);
    assert(ext4_mb_get_buddy_page_lock(&sb, 0, &b, 0) == -ENOMEM);
    assert(!b.bd_bitmap_folio && !b.bd_buddy_folio);

    reset(); push(a); push(NULL);
    assert(ext4_mb_get_buddy_page_lock(&sb, 0, &b, 0) == -ENOMEM);
    ext4_mb_put_buddy_page_lock(&b);
    assert(a->refs == 0 && !a->locked);

    reset(); sb.s_blocksize = 1024; sb.s_blocksize_bits = 10; push(a);
    assert(ext4_mb_get_buddy_page_lock(&sb, 0, &b, 0) == 0);
    assert(consumed == 1 && !b.bd_buddy_folio);
    ext4_mb_put_buddy_page_lock(&b);
    assert(a->refs == 0 && !a->locked);

    reset(); missing_group = 1;
    assert(ext4_mb_load_buddy_gfp(&sb, 0, &b, 0) == -EFSCORRUPTED);
    assert(consumed == 0);
    puts("12 EXT4 folio compatibility cases passed");
    return 0;
}
'''


class Ext4FolioCompatibility(unittest.TestCase):
    def test_real_mballoc_helpers(self):
        recipe = Path(__file__).resolve().parents[1]
        kernel = Path(os.environ.get('FLOURITE_KERNEL_SRC', recipe.parent / 'sm7635'))
        revision = os.environ.get('FLOURITE_TEST_MBALLOC_REVISION')
        if revision:
            source = subprocess.check_output(
                ['git', '-C', str(kernel), 'show', f'{revision}:fs/ext4/mballoc.c'], text=True)
        else:
            source = (kernel / 'fs/ext4/mballoc.c').read_text()
        lock_start = source.index('static int ext4_mb_get_buddy_page_lock(')
        lock_end = source.index('/*\n * Locking note:', lock_start)
        load_start = source.index('static noinline_for_stack int\next4_mb_load_buddy_gfp(')
        load_end = source.index('\nstatic int ext4_mb_load_buddy(', load_start)
        code = STUBS + source[lock_start:lock_end] + source[load_start:load_end] + CASES
        with tempfile.TemporaryDirectory(prefix='flourite-ext4-test-') as tmp:
            harness = Path(tmp) / 'harness.c'
            program = Path(tmp) / 'harness'
            harness.write_text(code)
            subprocess.run(shlex.split(os.environ.get('CC', 'cc')) + [
                '-std=gnu11', '-O1', '-Wall', '-Werror', '-Wno-unused-function',
                '-fsanitize=undefined', '-fno-sanitize-recover=all',
                str(harness), '-o', str(program)], check=True)
            subprocess.run([str(program)], check=True)


if __name__ == '__main__':
    unittest.main()
