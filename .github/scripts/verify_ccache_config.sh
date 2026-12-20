#!/usr/bin/env bash
# ccache 配置快速自检（main / dev 的 Cache Audit 工作流共用；不编译固件，约 1 分钟）：
#   1) 从 release.yml 抽取 .config heredoc → make defconfig →
#      断言 CONFIG_DEVEL=y / CONFIG_CCACHE=y 在 defconfig 后仍保留；
#   2) 探测 rules.mk 是否把 ccache 包进 TARGET_CC / HOSTCC，CCACHE_DIR 是否指向 $(TOPDIR)/.ccache；
#   3) ccache 功能自测：同一源码编译两次应为 1 miss + 1 hit、0 errors。
# 依赖由各工作流的 "Install minimal deps" 步骤安装；请在仓库根目录运行。
set -euo pipefail

python3 - <<'PY'
import os, pathlib, re

wf = pathlib.Path('.github/workflows/release.yml').read_text(encoding='utf-8').replace('\r\n', '\n')
m = re.search(r"cat > \.config <<EOF\n(.*?)\n +EOF(?:\n|$)", wf, re.S)
assert m, "release.yml 中未找到 .config heredoc"
lines = m.group(1).splitlines()
# YAML run 块内每行缩进 10 空格，执行时由 shell 去掉；这里等价还原
body = "\n".join(l[10:] if l.startswith(" " * 10) else l for l in lines)
# 优先用 job/workflow env；缺失时回退读取 release.yml 顶层 env（单一事实来源，避免分支漏配）
for k in ("BOARD", "SUBTARGET"):
    v = os.environ.get(k)
    if not v:
        mm = re.search(r'^  %s:\s*[\'"]?([A-Za-z0-9_.-]+)' % k, wf, re.M)
        assert mm, "缺少 %s：请在工作流 env 或 release.yml 顶层 env 中定义" % k
        v = mm.group(1)
    body = body.replace("${%s}" % k, v)
pathlib.Path('.config').write_text(body + "\n", encoding='utf-8')
print("---- .config 输入 ----")
print(body)
PY
make defconfig
echo "---- defconfig 后相关项 ----"
grep -n -E 'CCACHE' .config || true

grep -q '^CONFIG_DEVEL=y$' .config
grep -q '^CONFIG_CCACHE=y$' .config
echo "✓ CONFIG_DEVEL=y 与 CONFIG_CCACHE=y 在 make defconfig 后保留"

{
  echo 'TOPDIR := $(CURDIR)'
  echo 'include $(TOPDIR)/rules.mk'
  echo 'probe:'
  printf '\t@echo "TARGET_CC=$(TARGET_CC)"\n'
  printf '\t@echo "HOSTCC=$(HOSTCC)"\n'
  printf '\t@echo "CCACHE_DIR=$(CCACHE_DIR)"\n'
} > /tmp/probe.mk
OUT=$(make -s --no-print-directory -f /tmp/probe.mk probe)
echo "$OUT"
echo "$OUT" | grep -q '^TARGET_CC=ccache '
echo "$OUT" | grep -q '^HOSTCC=ccache '
echo "$OUT" | grep -q '^CCACHE_DIR=.*/\.ccache$'
echo "✓ TARGET_CC / HOSTCC 已由 rules.mk 包上 ccache，CCACHE_DIR=$(pwd)/.ccache"

export CCACHE_DIR="$PWD/.ccache-selftest"
export CCACHE_COMPILERCHECK='%compiler% -v'
export CCACHE_MAXSIZE=2G
export CCACHE_LOGFILE="$PWD/ccache-selftest.log"
echo 'int main(void){return 0;}' > /tmp/hello.c
ccache --version | head -1
ccache gcc -c /tmp/hello.c -o /tmp/hello.o
ccache gcc -c /tmp/hello.c -o /tmp/hello2.o
ccache -s -v > /tmp/ccache-stats.txt
echo "---- ccache stats ----"
cat /tmp/ccache-stats.txt

# 统计断言：宽正则解析而非固定整行 grep，提前兼容 ccache 版本升级后的输出差异
# （字段顺序/列宽/千位分隔符/百分比后缀/额外分组如 Local storage 的重复 Hits 行）。
# 若未来版本重命名统计项或改为机器可读格式，只需扩展这里的名称与数值映射。
python3 - <<'PY'
import pathlib, re

text = pathlib.Path('/tmp/ccache-stats.txt').read_text(encoding='utf-8', errors='replace')
# 空白仅限行内（[ \t]），数字允许千分位但拒绝畸形逗号（如 "1," 或 ",1"）
pat = re.compile(r'^[ \t]*(Hits|Misses|Cacheable calls|Errors)[ \t]*[:=][ \t]*([0-9]+(?:,[0-9]{3})*)(?:[ \t]*/[ \t]*([0-9]+(?:,[0-9]{3})*))?', re.M)
rows = {}
for name, val, denom in pat.findall(text):
    conv = lambda s: int(s.replace(',', '')) if s else None
    rows.setdefault(name, []).append((conv(val), conv(denom)))

print('parsed stats:', rows)


def has(name, value, denom=None):
    return any(v == value and (denom is None or d == denom) for v, d in rows.get(name, []))


# Summary 与 Local storage 都可能输出 Hits/Misses；只要存在一行命中目标口径即可
assert has('Hits', 1, 2), rows
assert has('Misses', 1, 2), rows
assert has('Cacheable calls', 2, 2), rows
# 0 errors：ccache 无错误时可能不输出 Errors 行，输出则要求全部为 0
assert all(v == 0 for v, _ in rows.get('Errors', [])), rows
print('✓ ccache 功能正常：1 miss + 1 hit，0 errors')
PY
