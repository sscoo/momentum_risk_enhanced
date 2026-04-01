# ===== 每日动量信号推送脚本 =====
"""
功能：运行动量策略，获取今日持仓信号，通过微信/邮件推送提醒

推送渠道（选择其一配置）：
  1. PushPlus（微信推送，最简单，免费）  https://www.pushplus.plus
  2. 企业微信机器人（推荐团队使用）
  3. 邮件（SMTP）

使用方法：
  python daily_signal_push.py

定时运行：
  GitHub Actions：  .github/workflows/daily_push.yml  (UTC 08:05 = 北京 16:05)
  Windows 任务计划：每个工作日 16:00 触发
  Linux crontab：  0 16 * * 1-5 python /path/to/daily_signal_push.py

GitHub Actions Secrets 对应关系：
  PUSHPLUS_TOKEN  →  PUSHPLUS_TOKEN
  WECOM_WEBHOOK   →  WECOM_WEBHOOK
"""

import sys
import os
import datetime
import importlib.util
import traceback
import requests
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

# ============================================================
#  ★ 推送配置区（修改这里）
# ============================================================

# --- 方案1：PushPlus 微信推送（免费，推荐个人使用）---
# 优先从环境变量读取（GitHub Actions Secrets），其次用下面填写的值
# 去 https://www.pushplus.plus 注册后，在「我的」->「一对一推送」获取 token
PUSHPLUS_TOKEN = os.environ.get("PUSHPLUS_TOKEN", "") or ""  # ← 或直接填入 token

# --- 方案2：企业微信群机器人（推荐团队使用）---
# 优先从环境变量读取（GitHub Actions Secrets）
WECOM_WEBHOOK = os.environ.get("WECOM_WEBHOOK", "") or ""   # ← 或直接填入 Webhook URL

# --- 方案3：邮件推送（SMTP）---
EMAIL_CONFIG = {
    "enabled": False,             # 改为 True 启用
    "smtp_host": "smtp.qq.com",   # QQ邮箱: smtp.qq.com | 163邮箱: smtp.163.com
    "smtp_port": 465,
    "use_ssl": True,
    "sender": "",                 # ← 发件人邮箱
    "password": "",               # ← 邮箱授权码（非登录密码）
    "receivers": [],              # ← 收件人列表，如 ["abc@qq.com"]
}

# --- 策略参数 ---
STRATEGY_CONFIG = {
    'lookback_days': 13,
    'multi_asset': False,
    'top_n': 2,
    'enable_momentum_decay_check': True,
    'short_momentum_days': 4,
    'momentum_decay_threshold': -0.5,
    'enable_peak_drawdown_check': True,
    'peak_lookback_days': 10,
    'peak_drawdown_threshold': 0.05,
    'peak_drawdown_exit_threshold': 0.1,
    'enable_relative_strength_check': True,
    'rank_drop_threshold': 3,
    'enable_dynamic_rebalance': True,
    'weak_position_threshold': 0.5,
}

# ============================================================
#  策略运行逻辑
# ============================================================

def load_modules():
    """动态加载数据源和策略模块"""
    script_dir = os.path.dirname(os.path.abspath(__file__))

    # 加载 akshare 数据源
    ds_path = os.path.join(script_dir, "momentem_strategy-akshare数据源.py")
    if not os.path.exists(ds_path):
        raise FileNotFoundError(f"数据源文件不存在: {ds_path}")
    spec = importlib.util.spec_from_file_location("akshare_ds", ds_path)
    ds = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ds)

    # 直接从数据源文件所在目录加载策略类（不重新 exec 整个策略文件，避免副作用）
    # EnhancedRiskMomentumStrategy 仅依赖 pandas / numpy，可直接 exec 纯定义部分
    strategy_path = os.path.join(script_dir, "momentum_strategy_enhanced_risk copy.py")
    if not os.path.exists(strategy_path):
        raise FileNotFoundError(f"策略文件不存在: {strategy_path}")
    spec2 = importlib.util.spec_from_file_location("enhanced_strategy", strategy_path)
    strategy_mod = importlib.util.module_from_spec(spec2)
    # 注入 __file__ 让策略模块内部路径计算正确
    strategy_mod.__file__ = strategy_path
    spec2.loader.exec_module(strategy_mod)

    return ds, strategy_mod


def get_today_signal():
    """
    获取今日持仓信号（含完整增强风险管理逻辑）

    核心：使用 backtest_with_enhanced_risk_control() 而非 calculate_enhanced_signals()，
    确保峰值回撤强制退出、动量衰减检测、冷却期过滤等风控逻辑全部生效。
    """
    import pandas as pd
    ds, strategy_mod = load_modules()

    print("📡 正在获取 ETF 数据...")
    etf_data = ds.get_all_enhanced_etf_data()

    if not etf_data:
        return None, "获取 ETF 数据失败"

    EnhancedRiskMomentumStrategy = strategy_mod.EnhancedRiskMomentumStrategy
    strategy = EnhancedRiskMomentumStrategy(etf_data, **STRATEGY_CONFIG)

    # ✅ 使用完整风控回测（含峰值回撤强制退出、动量衰减检测、冷却期等）
    # 取近 90 天数据，避免回测过久耗时
    print("🔍 计算今日增强风险信号（完整风控逻辑）...")
    today_str = datetime.date.today().strftime('%Y-%m-%d')
    start_str = (datetime.date.today() - datetime.timedelta(days=90)).strftime('%Y-%m-%d')

    results = strategy.backtest_with_enhanced_risk_control(
        initial_capital=10_000_000,
        trading_cost=0.0001,
        start_date=start_str,
        end_date=today_str,
    )

    if results.empty:
        return None, "回测结果为空"

    last = results.iloc[-1]
    today_date = last['date']

    # --- 今日实际持仓信号（风控后） ---
    actual_position = last.get('actual_position', '无数据')    # 当前实际持仓
    signal_position = last.get('position', '无数据')           # 动量信号（次日执行）
    best_momentum   = last.get('best_momentum', float('nan'))
    risk_exit_today = bool(last.get('risk_exit', 0))

    # --- 从 calculate_enhanced_signals 获取完整排行和风险细节 ---
    signals_df = strategy.calculate_enhanced_signals()
    sig_last = signals_df.iloc[-1] if not signals_df.empty else {}

    ranked = sig_last.get('ranked_assets', []) if hasattr(sig_last, 'get') else []

    # 构建 Top5 排行（显示调整后动量）
    top5 = []
    medal_emoji = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]
    for i, (name, mom) in enumerate(ranked[:5]):
        medal = medal_emoji[i] if i < len(medal_emoji) else f"{i+1}."
        top5.append(f"{medal} {name}: {mom:+.2f}%")

    # --- 提取风险警告（峰值回撤 / 动量衰减）---
    risk_warnings = []
    if hasattr(sig_last, 'get'):
        for name, _ in ranked[:8]:
            # 峰值回撤警告
            drawdown_key = f'{name}_peak_drawdown'
            dd = sig_last.get(drawdown_key, None)
            if dd is not None and not (dd != dd) and dd <= -STRATEGY_CONFIG['peak_drawdown_threshold'] * 100:
                level = "🚨强制退出" if dd <= -STRATEGY_CONFIG['peak_drawdown_exit_threshold'] * 100 else "⚠️预警"
                risk_warnings.append(f"{level} {name} 峰值回撤 {dd:.1f}%")

            # 动量衰减警告
            decay_key = f'{name}_momentum_decay'
            if sig_last.get(decay_key, False):
                risk_warnings.append(f"📉 {name} 短期动量衰减")

    ds.close_wind()

    result = {
        "date":            today_date.strftime('%Y-%m-%d') if hasattr(today_date, 'strftime') else str(today_date),
        "actual_position": actual_position,   # 当前持仓（已经过风控）
        "signal_position": signal_position,   # 明日信号（动量排名）
        "best_momentum":   round(float(best_momentum), 2) if best_momentum == best_momentum else 0,
        "top5":            top5,
        "ranked_assets":   ranked,
        "risk_exit_today": risk_exit_today,
        "risk_warnings":   risk_warnings,
        "is_empty":        actual_position in ['空仓', '无数据'],
    }
    return result, None


# ============================================================
#  消息格式化
# ============================================================

def format_message(result: dict, fmt='text') -> tuple[str, str]:
    """
    格式化推送消息（含增强风险信息）
    返回 (title, body)
    """
    date_str        = result['date']
    actual_pos      = result['actual_position']
    signal_pos      = result['signal_position']
    momentum        = result['best_momentum']
    top5_lines      = '\n'.join(result['top5'])
    risk_exit       = result.get('risk_exit_today', False)
    risk_warnings   = result.get('risk_warnings', [])

    # 当前持仓行
    if actual_pos in ('空仓', '无数据'):
        holding_line = "📭 当前持仓：空仓"
    else:
        holding_line = f"📦 当前持仓：{actual_pos}"

    # 明日信号行
    if signal_pos in ('空仓', '无数据'):
        signal_line = "⚠️ 明日信号：空仓（建议观望）"
        pos_display = "空仓"
    else:
        signal_line = f"✅ 明日信号：{signal_pos}"
        pos_display = signal_pos

    # 风控触发行
    risk_exit_line = "🚨 今日风控：触发强制退出！" if risk_exit else ""

    # 风险警告块
    if risk_warnings:
        warn_block = "\n⚠️ 风险预警\n" + '\n'.join(f"  {w}" for w in risk_warnings)
    else:
        warn_block = ""

    title = f"📈 动量信号 {date_str} | {pos_display}"

    if fmt == 'html':
        warn_html = ""
        if risk_warnings:
            items = ''.join(f"<li>{w}</li>" for w in risk_warnings)
            warn_html = f"<hr><h4>⚠️ 风险预警</h4><ul>{items}</ul>"
        risk_exit_html = f'<p style="color:red;"><b>{risk_exit_line}</b></p>' if risk_exit else ""

        body = f"""
<h3>📊 增强风险管理动量策略 · 每日信号</h3>
<p><b>日期：</b>{date_str}</p>
<p>{holding_line}</p>
<p>{signal_line}</p>
<p><b>最强动量：</b>{momentum:+.2f}%</p>
{risk_exit_html}
{warn_html}
<hr>
<h4>📋 动量排行 Top5（风险调整后）</h4>
<pre>{top5_lines}</pre>
<hr>
<p style="color:gray;font-size:12px;">
  策略：EnhancedRiskMomentumStrategy | 数据：新浪财经(AKShare)<br>
  风控：峰值回撤 {STRATEGY_CONFIG['peak_drawdown_exit_threshold']*100:.0f}% 强退 ·
  动量衰减检测 · 冷却期 {STRATEGY_CONFIG.get('cooldown_days',5)}天
</p>
"""
    else:
        risk_exit_str = f"\n{risk_exit_line}" if risk_exit else ""
        body = f"""📊 增强风险管理动量策略 · 每日信号

📅 日期：{date_str}
{holding_line}
{signal_line}
最强动量：{momentum:+.2f}%{risk_exit_str}{warn_block}

📋 动量排行 Top5（风险调整后）
{top5_lines}

---
策略：EnhancedRiskMomentumStrategy
风控：峰值回撤{STRATEGY_CONFIG['peak_drawdown_exit_threshold']*100:.0f}%强退 | 动量衰减检测 | 冷却期
数据：新浪财经 (AKShare)
"""
    return title, body


# ============================================================
#  推送渠道
# ============================================================

def push_pushplus(title: str, body: str):
    """PushPlus 微信推送"""
    if not PUSHPLUS_TOKEN:
        print("  ⏭️ PushPlus token 未配置，跳过")
        return False
    url = "https://www.pushplus.plus/send"
    payload = {
        "token": PUSHPLUS_TOKEN,
        "title": title,
        "content": body,
        "template": "txt",
    }
    resp = requests.post(url, json=payload, timeout=10)
    data = resp.json()
    if data.get("code") == 200:
        print("  ✅ PushPlus 推送成功")
        return True
    else:
        print(f"  ❌ PushPlus 推送失败: {data}")
        return False


def push_wecom(title: str, body: str):
    """企业微信群机器人推送"""
    if not WECOM_WEBHOOK:
        print("  ⏭️ 企业微信 Webhook 未配置，跳过")
        return False
    payload = {
        "msgtype": "text",
        "text": {
            "content": f"{title}\n\n{body}"
        }
    }
    resp = requests.post(WECOM_WEBHOOK, json=payload, timeout=10)
    data = resp.json()
    if data.get("errcode") == 0:
        print("  ✅ 企业微信推送成功")
        return True
    else:
        print(f"  ❌ 企业微信推送失败: {data}")
        return False


def push_email(title: str, body_html: str):
    """邮件推送"""
    cfg = EMAIL_CONFIG
    if not cfg["enabled"]:
        print("  ⏭️ 邮件未启用，跳过")
        return False

    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = title
        msg["From"] = cfg["sender"]
        msg["To"] = ", ".join(cfg["receivers"])
        msg.attach(MIMEText(body_html, "html", "utf-8"))

        if cfg["use_ssl"]:
            smtp = smtplib.SMTP_SSL(cfg["smtp_host"], cfg["smtp_port"])
        else:
            smtp = smtplib.SMTP(cfg["smtp_host"], cfg["smtp_port"])
            smtp.starttls()

        smtp.login(cfg["sender"], cfg["password"])
        smtp.sendmail(cfg["sender"], cfg["receivers"], msg.as_string())
        smtp.quit()
        print("  ✅ 邮件推送成功")
        return True
    except Exception as e:
        print(f"  ❌ 邮件推送失败: {e}")
        return False


# ============================================================
#  主入口
# ============================================================

def main():
    print("\n" + "=" * 60)
    print("🚀 每日动量策略信号推送")
    print(f"⏰ 运行时间: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)

    # 判断是否为交易日（简单判断周末）
    today = datetime.date.today()
    if today.weekday() >= 5:  # 5=周六, 6=周日
        print("⏸️ 今天是周末，非交易日，跳过推送")
        return

    # 获取信号
    try:
        result, err = get_today_signal()
    except Exception as e:
        result, err = None, str(e)
        traceback.print_exc()

    if result is None:
        print(f"❌ 获取信号失败: {err}")
        # 推送错误通知
        title = f"❌ 动量策略运行失败 {datetime.date.today()}"
        body = f"错误信息：{err}"
        push_pushplus(title, body)
        push_wecom(title, body)
        return

    # 格式化消息
    title, body_text = format_message(result, fmt='text')
    _, body_html = format_message(result, fmt='html')

    print(f"\n{'='*60}")
    print("📨 即将推送：")
    print(body_text)
    print("=" * 60)

    # 执行推送
    print("\n📤 推送中...")
    push_pushplus(title, body_text)
    push_wecom(title, body_text)
    push_email(title, body_html)

    print("\n✅ 推送任务完成")


if __name__ == "__main__":
    main()
