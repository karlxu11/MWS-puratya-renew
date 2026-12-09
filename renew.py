name: 🚀 MWS 自动续期与离线唤醒
on:
  schedule:
    - cron: '0 1 * * 1,3,5'
  workflow_dispatch: {}
permissions:
  contents: read
  actions: write
jobs:
  renew:
    runs-on: ubuntu-latest
    timeout-minutes: 30
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: '3.12' }
      - name: 安装依赖
        run: |
          sudo apt-get update && sudo apt-get install -y xvfb
          pip install requests patchright
          patchright install chromium --with-deps
      - name: 运行续期
        env:
          MWS_TOKEN: ${{ secrets.MWS_TOKEN }}
          TG_BOT_TOKEN: ${{ secrets.TG_BOT_TOKEN }}
          TG_CHAT_ID: ${{ secrets.TG_CHAT_ID }}
          GH_PAT: ${{ secrets.GH_PAT }}
          TZ: Asia/Shanghai
        run: xvfb-run --auto-servernum --server-args="-screen 0 1366x900x24" python3 renew.py
      - if: always()
        uses: actions/upload-artifact@v4
        with: { name: dash-screenshots, path: ./screenshots/*.png, retention-days: 3 }
      - if: always()
        uses: Mattraks/delete-workflow-runs@v2
        with:
          token: ${{ github.token }}
          repository: ${{ github.repository }}
          retain_days: 0
          keep_minimum_runs: 3
