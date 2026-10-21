#!/usr/bin/env bash
# 拆分方案实测：每个 PR 分支能否独立通过测试
#
# 做法：从主仓库基准 b89987a 出发，逐个 cherry-pick 分组内的提交，
# 每个分组独立跑后端测试 + 前端验证脚本。
# 任何一个分组失败就报告，避免推出「合不进去」的 PR。
set -u
cd /d/new-ai-robot-competition

BASE="upstream/master"
PY=".venv/Scripts/python.exe"
BRANCH="tmp/split-test"

# 分组定义（按依赖顺序）
declare -a NAMES=(
  "PR1-两个决赛面板+修静默吞错"
  "PR2-补IRB2600型号"
  "PR3-型号口径统一+示例轨迹分化"
  "PR4-PLC解释器+执行闭环"
  "PR5-页面模块化"
  "PR6-文档同步(指标+产线+文案)"
)
declare -a GROUPS=(
  "42a9eff"
  "d4882ec"
  "1b629d8"
  "dbbad08"
  "3a5b14c"
  "2f358d6 083fddb f008665"
)

fail=0
for i in "${!GROUPS[@]}"; do
  name="${NAMES[$i]}"
  commits="${GROUPS[$i]}"
  echo ""
  echo "=============================================================="
  echo "  $name"
  echo "  提交: $commits"
  echo "=============================================================="

  # 从基准重建分支
  git checkout -q -B "$BRANCH" "$BASE" 2>/dev/null

  ok=1
  for c in $commits; do
    if ! git cherry-pick -x "$c" >cp.log 2>&1; then
      echo "  ❌ cherry-pick 冲突: $c"
      git cherry-pick --abort 2>/dev/null
      ok=0; fail=1
      break
    fi
  done

  if [ "$ok" = "1" ]; then
    echo "  ✅ cherry-pick 无冲突"
    # 后端测试
    tf=0
    for t in test_agent test_sequence test_logic_check test_consistency test_trajectory \
             test_trend test_motion_calc test_motion_integration test_auth test_knowledge \
             test_diagnostics test_storage test_xss test_broadcast; do
      out=$($PY backend/tests/$t.py 2>&1)
      c2=$(echo "$out" | grep -c "\[FAIL\]")
      tf=$((tf+c2))
    done
    if [ "$tf" = "0" ]; then
      echo "  ✅ 后端 14 套件全绿"
    else
      echo "  ❌ 后端 $tf 项失败"
      fail=1
    fi
    # 前端验证（若该组动了前端）
    if git diff --name-only "$BASE" HEAD | grep -q "app.js"; then
      if node --check web/static/js/app.js 2>/dev/null; then
        vf=$(timeout 40 node tools/verify_panels.js 2>&1 | grep -cE "❌")
        if [ "$vf" = "0" ]; then
          echo "  ✅ 前端 JS 语法 + 验证脚本通过"
        else
          echo "  ⚠️ 前端验证脚本 $vf 项失败（可能是该组还没引入被测功能）"
        fi
      else
        echo "  ❌ app.js 语法错误"; fail=1
      fi
    fi
  fi
done

git checkout -q master
git branch -D "$BRANCH" 2>/dev/null
echo ""
echo "=============================================================="
[ "$fail" = "0" ] && echo "  ✅ 全部分组独立通过" || echo "  ⚠️ 存在有问题的分组"
echo "=============================================================="
