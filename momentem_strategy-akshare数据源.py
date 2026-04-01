# ===== AKShare（新浪财经）数据获取模块 =====
"""
使用 akshare 的新浪财经接口替代 Wind 数据源
接口：ak.fund_etf_hist_sina(symbol)
symbol 格式：sh前缀（上海）或 sz前缀（深圳）+ 6位代码
例如：'sh510050'，'sz159949'

注意：新浪接口返回的是不复权价格，数据覆盖时间较长
"""

import akshare as ak
import pandas as pd
import numpy as np
import datetime
import os
import time

# 创建数据目录（如果不存在）
if not os.path.exists('data'):
    os.makedirs('data')

# ===== ETF代码列表 =====
# akshare 新浪格式：sh/sz + 6位代码
enhanced_etf_codes = {
    '黄金ETF':       'sh518880',   # 华安黄金ETF
    '国债5年ETF':    'sh511010',   # 国泰上证5年期国债ETF
    '红利ETF':       'sh510880',   # 红利ETF
    '嘉实原油LOF':   'sz160723',   # 嘉实原油LOF
    '上证50ETF':     'sh510050',   # 上证50ETF
    '沪深300ETF':    'sh510300',   # 沪深300ETF
    '中证500ETF':    'sh510500',   # 中证500ETF
    '中证1000ETF':   'sh512100',   # 中证1000ETF
    '纳指ETF':       'sh513100',   # 纳斯达克100ETF
    '标普500ETF':    'sh513500',   # 标普500ETF
    '日经225ETF':    'sh513880',   # 日经225ETF
    '恒生科技ETF':   'sh513130',   # 恒生科技ETF
    '科创50ETF':     'sh588000',   # 科创50ETF
    '创业板50ETF':   'sz159949',   # 创业板50ETF
    '中证2000ETF':   'sh563300',   # 中证2000ETF
    '恒生互联网ETF': 'sz159740',   # 恒生互联网ETF
    '有色ETF':       'sz159980',   # 有色金属ETF
}

# ===== 数据获取函数 =====

def get_enhanced_etf_data(symbol, name='', period=600):
    """
    使用 akshare 新浪财经接口获取 ETF 历史数据。

    参数：
    - symbol: 新浪格式代码，如 'sh510050'
    - name:   ETF名称（仅用于日志输出）
    - period: 回溯天数（用于过滤，实际新浪接口返回全历史）

    返回：
    - DataFrame，列含 date / open / high / low / close / volume
    - 获取失败时返回 None
    """
    try:
        print(f"  从新浪财经获取 {name}({symbol}) 数据...")

        df = ak.fund_etf_hist_sina(symbol=symbol)

        if df is None or len(df) == 0:
            print(f"  ❌ {symbol} 返回空数据")
            return None

        # ---------- 标准化列名 ----------
        # akshare 返回列：date / open / high / low / close / volume
        # 部分版本也可能是 '日期' / '开盘' … 做兼容处理
        col_map = {
            '日期': 'date', '开盘': 'open', '最高': 'high',
            '最低': 'low',  '收盘': 'close', '成交量': 'volume',
            'date': 'date', 'open': 'open', 'high': 'high',
            'low': 'low',   'close': 'close', 'volume': 'volume',
        }
        df = df.rename(columns={c: col_map[c] for c in df.columns if c in col_map})

        required = {'date', 'open', 'high', 'low', 'close'}
        if not required.issubset(df.columns):
            print(f"  ❌ {symbol} 数据列不完整: {list(df.columns)}")
            return None

        # ---------- 类型转换 ----------
        df['date'] = pd.to_datetime(df['date'])
        for col in ['open', 'high', 'low', 'close']:
            df[col] = pd.to_numeric(df[col], errors='coerce')
        if 'volume' in df.columns:
            df['volume'] = pd.to_numeric(df['volume'], errors='coerce')
        else:
            df['volume'] = np.nan

        # ---------- 清洗与排序 ----------
        df = df.dropna(subset=['date', 'close'])
        df = df[(df['close'] > 0) & (df['open'] > 0) &
                (df['high'] > 0) & (df['low']  > 0)]
        df = df.sort_values('date').reset_index(drop=True)

        # ---------- 按 period 过滤 ----------
        cutoff = pd.Timestamp.now() - pd.Timedelta(days=period * 2)
        df = df[df['date'] >= cutoff].reset_index(drop=True)

        if len(df) < 50:
            print(f"  ⚠️ {name}({symbol}) 过滤后数据量不足: {len(df)} 条")
            return None

        print(f"  ✅ 成功获取 {len(df)} 条数据 "
              f"({df['date'].iloc[0].strftime('%Y-%m-%d')} ~ "
              f"{df['date'].iloc[-1].strftime('%Y-%m-%d')})")
        return df

    except Exception as e:
        print(f"  ❌ 获取 {name}({symbol}) 数据异常: {e}")
        import traceback
        traceback.print_exc()
        return None


def calculate_momentum(df, lookback_days=20):
    """
    计算动量指标（相对 lookback_days 天前的涨幅百分比）
    """
    df = df.copy()
    df['momentum'] = (df['close'] / df['close'].shift(lookback_days) - 1) * 100
    return df


def get_all_enhanced_etf_data(period=600):
    """
    获取全部 ETF 数据，与 Wind 版本接口保持一致。

    返回：
    - dict { ETF名称: DataFrame }
    """
    all_data = {}
    successful_count = 0
    failed_etfs = []

    print(f"\n{'='*60}")
    print(f"📡 数据源：AKShare 新浪财经接口")
    print(f"📊 开始获取 {len(enhanced_etf_codes)} 个 ETF 的数据...")
    print(f"{'='*60}")

    for name, symbol in enhanced_etf_codes.items():
        print(f"\n正在获取 {name} ({symbol})...")
        df = get_enhanced_etf_data(symbol, name=name, period=period)

        if df is not None and len(df) >= 30:
            df = calculate_momentum(df)
            all_data[name] = df
            successful_count += 1
            print(f"✅ 成功: {name} | {len(df)} 条记录")
        else:
            failed_etfs.append(name)
            print(f"❌ 失败: {name}")

        # 避免请求过快触发限流
        time.sleep(0.3)

    print(f"\n{'='*60}")
    print(f"📊 数据获取总结:")
    print(f"   成功: {successful_count}/{len(enhanced_etf_codes)} 个 ETF")
    if failed_etfs:
        print(f"   失败: {', '.join(failed_etfs)}")
    print(f"{'='*60}\n")

    return all_data


def close_wind():
    """
    兼容接口：akshare 无需关闭连接，此函数仅保持与 Wind 版本的接口一致。
    """
    print("ℹ️ AKShare 无需关闭连接（无状态 HTTP 接口）")
