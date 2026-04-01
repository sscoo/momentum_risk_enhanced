# ===== 增强风险管理的动量策略 =====
"""
本文件提供多种风险管理增强方案，解决标的大涨后回落的问题

主要改进：
1. 短期动量衰减检测 - 检测动量是否正在减弱
2. 峰值回撤监控 - 监控标的从近期高点的回撤
3. 动态止盈/止损 - 更激进的止盈止损机制
4. 相对强度再平衡 - 当持仓标的相对其他标的明显走弱时主动换仓
5. 波动率调整 - 根据波动率动态调整持仓
"""

import pandas as pd
import numpy as np
from typing import Dict, Tuple, List

class EnhancedRiskMomentumStrategy:
    """
    增强风险管理的动量策略
    
    新增风险控制机制：
    1. 动量衰减检测：比较短期与长期动量，发现趋势反转
    2. 峰值回撤监控：监控标的从近期高点的回撤幅度
    3. 相对强度变化：监控持仓标的相对排名的变化
    4. 动态再平衡：当风险指标触发时主动调仓
    """
    
    def __init__(
        self,
        etf_data,
        # 基础动量参数
        lookback_days=13,
        multi_asset=False,
        top_n=2,
        
        # 【新增】动量衰减检测参数
        enable_momentum_decay_check=True,
        short_momentum_days=3,  # 短期动量天数
        momentum_decay_threshold=-0.5,  # 短期动量相对长期动量的衰减阈值(%)
        
        # 【新增】峰值回撤监控参数
        enable_peak_drawdown_check=True,
        peak_lookback_days=10,  # 监控过去N天的峰值
        peak_drawdown_threshold=0.05,  # 从峰值回撤超过5%时警告
        peak_drawdown_exit_threshold=0.08,  # 从峰值回撤超过8%时强制退出
        
        # 【新增】相对强度变化检测
        enable_relative_strength_check=True,
        rank_drop_threshold=3,  # 排名下降超过N位时触发警告
        
        # 【新增】持仓再平衡参数
        enable_dynamic_rebalance=True,
        rebalance_check_frequency=1,  # 每N天检查一次是否需要再平衡
        weak_position_threshold=0.3,  # 当持仓标的动量低于最强标的30%时考虑换仓
        
        # 原有参数
        overheat_threshold_pct=15.0,
        overheat_penalty=0.5,
        cooldown_days=5,
        base_stop_loss_pct=0.08,
        take_profit_pct=0.09,
        trail_stop_loss_pct=0.07,
        trail_stop_profit_pct=0.05,
        vol_stop_multiplier=2.5,
    ):
        # 基础参数
        self.etf_data = etf_data
        self.lookback_days = lookback_days
        self.multi_asset = multi_asset
        self.top_n = top_n
        
        # 【新增】动量衰减检测参数
        self.enable_momentum_decay_check = enable_momentum_decay_check
        self.short_momentum_days = short_momentum_days
        self.momentum_decay_threshold = momentum_decay_threshold
        
        # 【新增】峰值回撤监控参数
        self.enable_peak_drawdown_check = enable_peak_drawdown_check
        self.peak_lookback_days = peak_lookback_days
        self.peak_drawdown_threshold = peak_drawdown_threshold
        self.peak_drawdown_exit_threshold = peak_drawdown_exit_threshold
        
        # 【新增】相对强度检测参数
        self.enable_relative_strength_check = enable_relative_strength_check
        self.rank_drop_threshold = rank_drop_threshold
        
        # 【新增】动态再平衡参数
        self.enable_dynamic_rebalance = enable_dynamic_rebalance
        self.rebalance_check_frequency = rebalance_check_frequency
        self.weak_position_threshold = weak_position_threshold
        
        # 原有参数
        self.overheat_threshold_pct = overheat_threshold_pct
        self.overheat_penalty = overheat_penalty
        self.cooldown_days = cooldown_days
        self.base_stop_loss_pct = base_stop_loss_pct
        self.take_profit_pct = take_profit_pct
        self.trail_stop_loss_pct = trail_stop_loss_pct
        self.trail_stop_profit_pct = trail_stop_profit_pct
        self.vol_stop_multiplier = vol_stop_multiplier
        
        # 内部状态
        self.portfolio_history = []
        self.holdings = {}
        
    def calculate_short_term_momentum(self, df, date, days=3):
        """计算短期动量"""
        date_data = df[df['date'] <= date]
        if len(date_data) >= days + 1:
            current_price = date_data.iloc[-1]['close']
            past_price = date_data.iloc[-(days+1)]['close']
            return (current_price / past_price - 1) * 100
        return None
    
    def calculate_peak_drawdown(self, df, date, lookback_days=10):
        """
        计算从近期峰值的回撤
        返回: (peak_price, current_price, drawdown_pct)
        """
        date_data = df[df['date'] <= date]
        if len(date_data) >= lookback_days:
            recent_prices = date_data.tail(lookback_days)['close']
            peak_price = recent_prices.max()
            current_price = date_data.iloc[-1]['close']
            drawdown = (current_price / peak_price - 1) * 100
            return peak_price, current_price, drawdown
        return None, None, None
    
    def check_momentum_decay(self, name, row, long_momentum):
        """
        检查动量衰减
        返回: (is_decaying, short_momentum, decay_ratio)
        """
        if not self.enable_momentum_decay_check:
            return False, None, None
        
        short_momentum_key = f'{name}_short_momentum'
        if short_momentum_key not in row or pd.isna(row[short_momentum_key]):
            return False, None, None
        
        short_momentum = row[short_momentum_key]
        
        # 计算短期相对长期的衰减比例
        if long_momentum > 0:
            decay_ratio = ((short_momentum - long_momentum) / abs(long_momentum)) * 100
        else:
            decay_ratio = 0
        
        # 如果短期动量明显低于长期动量，说明趋势正在减弱
        is_decaying = decay_ratio < self.momentum_decay_threshold
        
        return is_decaying, short_momentum, decay_ratio
    
    def check_peak_drawdown_risk(self, name, row):
        """
        检查峰值回撤风险
        返回: (risk_level, peak_price, current_price, drawdown_pct)
        risk_level: 'none', 'warning', 'exit'
        """
        if not self.enable_peak_drawdown_check:
            return 'none', None, None, None
        
        peak_key = f'{name}_peak_price'
        drawdown_key = f'{name}_peak_drawdown'
        
        if peak_key not in row or drawdown_key not in row:
            return 'none', None, None, None
        
        peak_price = row[peak_key]
        current_price = row[f'{name}_price']
        drawdown_pct = row[drawdown_key]
        
        if pd.isna(drawdown_pct):
            return 'none', peak_price, current_price, drawdown_pct
        
        # 判断风险级别
        if drawdown_pct <= -self.peak_drawdown_exit_threshold * 100:
            return 'exit', peak_price, current_price, drawdown_pct
        elif drawdown_pct <= -self.peak_drawdown_threshold * 100:
            return 'warning', peak_price, current_price, drawdown_pct
        else:
            return 'none', peak_price, current_price, drawdown_pct
    
    def check_relative_strength_change(self, name, current_rank, prev_rank):
        """
        检查相对强度变化
        返回: (is_weakening, rank_change)
        """
        if not self.enable_relative_strength_check:
            return False, 0
        
        if prev_rank is None:
            return False, 0
        
        rank_change = current_rank - prev_rank
        is_weakening = rank_change > self.rank_drop_threshold
        
        return is_weakening, rank_change
    
    def calculate_enhanced_signals(self):
        """
        计算增强的交易信号
        增加短期动量、峰值回撤等指标
        """
        # 获取所有日期
        all_dates = set()
        for name, df in self.etf_data.items():
            all_dates.update(df['date'].tolist())
        all_dates = sorted(list(all_dates))
        
        signals = []
        prev_ranks = {}  # 记录上一期的排名
        
        for date in all_dates:
            date_signals = {'date': date}
            
            # 计算所有ETF的各种指标
            momentum_values = {}
            adjusted_momentum_values = {}
            
            for name, df in self.etf_data.items():
                date_data = df[df['date'] <= date]
                
                if len(date_data) >= self.lookback_days + 1:
                    current_price = date_data.iloc[-1]['close']
                    past_price = date_data.iloc[-(self.lookback_days+1)]['close']
                    
                    # 基础动量（长期）
                    long_momentum = (current_price / past_price - 1) * 100
                    momentum_values[name] = long_momentum
                    
                    # 【新增】短期动量
                    short_momentum = self.calculate_short_term_momentum(
                        df, date, self.short_momentum_days
                    )
                    
                    # 【新增】峰值回撤
                    peak_price, _, peak_drawdown = self.calculate_peak_drawdown(
                        df, date, self.peak_lookback_days
                    )
                    
                    # 记录所有指标
                    date_signals[f'{name}_momentum'] = long_momentum
                    date_signals[f'{name}_short_momentum'] = short_momentum
                    date_signals[f'{name}_price'] = current_price
                    date_signals[f'{name}_peak_price'] = peak_price
                    date_signals[f'{name}_peak_drawdown'] = peak_drawdown
                    
                    # 【新增】风险调整后的动量
                    adjusted_momentum = long_momentum
                    
                    # 1. 过热惩罚（原有）
                    if long_momentum > self.overheat_threshold_pct:
                        adjusted_momentum *= self.overheat_penalty
                    
                    # 2. 动量衰减惩罚（新增）
                    if short_momentum is not None and long_momentum > 0:
                        decay_ratio = ((short_momentum - long_momentum) / abs(long_momentum)) * 100
                        if decay_ratio < self.momentum_decay_threshold:
                            # 短期动量衰减，进一步降低吸引力
                            adjusted_momentum *= 0.7
                            date_signals[f'{name}_momentum_decay'] = True
                    
                    # 3. 峰值回撤惩罚（新增）
                    if peak_drawdown is not None and peak_drawdown < -self.peak_drawdown_threshold * 100:
                        # 从峰值回撤较大，降低吸引力
                        adjusted_momentum *= 0.6
                        date_signals[f'{name}_peak_drawdown_warning'] = True
                    
                    adjusted_momentum_values[name] = adjusted_momentum
                    date_signals[f'{name}_adj_momentum'] = adjusted_momentum
                    
                    # 波动率
                    recent_returns = date_data['close'].pct_change().tail(self.lookback_days)
                    recent_vol = recent_returns.std() if len(recent_returns) > 1 else np.nan
                    date_signals[f'{name}_vol'] = recent_vol
            
            # 计算排名（用于检测相对强度变化）
            ranked_assets = sorted(
                adjusted_momentum_values.items(),
                key=lambda x: x[1],
                reverse=True
            )
            current_ranks = {name: idx for idx, (name, _) in enumerate(ranked_assets)}
            
            # 检测排名变化
            for name in current_ranks.keys():
                current_rank = current_ranks[name]
                prev_rank = prev_ranks.get(name, None)
                if prev_rank is not None:
                    rank_change = current_rank - prev_rank
                    date_signals[f'{name}_rank_change'] = rank_change
            
            prev_ranks = current_ranks.copy()
            
            # 决定持仓
            if momentum_values:
                if self.multi_asset:
                    # 多资产配置
                    positive_assets = [(n, m) for n, m in ranked_assets if m > 0]
                    selected = positive_assets[:self.top_n]
                    
                    if not selected:
                        date_signals['position'] = '空仓'
                        date_signals['weights'] = {'空仓': 1.0}
                        date_signals['best_momentum'] = 0
                    else:
                        total_m = sum([m for _, m in selected])
                        weights = {n: m / total_m for n, m in selected}
                        position_str = ",".join([f"{k}:{round(v*100)}%" for k, v in weights.items()])
                        date_signals['position'] = position_str
                        date_signals['weights'] = weights
                        date_signals['best_momentum'] = max(adjusted_momentum_values.values())
                else:
                    # 单资产配置
                    if ranked_assets and ranked_assets[0][1] > 0:
                        best_etf = ranked_assets[0][0]
                        best_momentum = ranked_assets[0][1]
                        date_signals['position'] = best_etf
                        date_signals['weights'] = {best_etf: 1.0}
                        date_signals['best_momentum'] = best_momentum
                    else:
                        date_signals['position'] = '空仓'
                        date_signals['weights'] = {'空仓': 1.0}
                        date_signals['best_momentum'] = 0
            else:
                date_signals['position'] = '无数据'
                date_signals['weights'] = {'无数据': 1.0}
                date_signals['best_momentum'] = np.nan
            
            date_signals['ranked_assets'] = ranked_assets
            signals.append(date_signals)
        
        return pd.DataFrame(signals)
    
    def backtest_with_enhanced_risk_control(
        self, 
        initial_capital=10000000, 
        trading_cost=0.0001,
        start_date='2023-01-01',  # 新增：回测开始日期，格式：'YYYY-MM-DD' 或 datetime对象
        end_date='2026-02-05'     # 新增：回测结束日期，格式：'YYYY-MM-DD' 或 datetime对象
    ):
        """
        带增强风险控制的回测
        
        参数:
        - initial_capital: 初始资金
        - trading_cost: 交易成本（双边）
        - start_date: 回测开始日期，None表示从最早数据开始
        - end_date: 回测结束日期，None表示到最新数据
        """
        signals = self.calculate_enhanced_signals()
        
        # 【新增】日期过滤
        if start_date is not None:
            if isinstance(start_date, str):
                start_date = pd.to_datetime(start_date)
            signals = signals[signals['date'] >= start_date]
            print(f"\n📅 回测从 {start_date.strftime('%Y-%m-%d')} 开始")
        
        if end_date is not None:
            if isinstance(end_date, str):
                end_date = pd.to_datetime(end_date)
            signals = signals[signals['date'] <= end_date]
            print(f"📅 回测到 {end_date.strftime('%Y-%m-%d')} 结束")
        
        if len(signals) == 0:
            print("❌ 指定日期范围内没有数据！")
            return pd.DataFrame()
        
        # 【重要】重置索引，避免在循环中使用原始索引导致越界错误
        signals = signals.reset_index(drop=True)
        
        print(f"✅ 回测数据范围: {signals['date'].iloc[0].strftime('%Y-%m-%d')} 至 {signals['date'].iloc[-1].strftime('%Y-%m-%d')} (共{len(signals)}天)")
        
        # 初始化
        capital = initial_capital
        portfolio_values = []
        actual_positions = []
        trade_costs = []
        risk_exits = []  # 记录风险退出事件
        
        current_position = None
        current_weights = {'空仓': 1.0}
        current_buy_price = {}  # 各持仓的买入价格
        current_buy_date = None
        current_peak_price = {}  # 各持仓的峰值价格
        
        cooldown = {name: 0 for name in self.etf_data.keys()}
        trade_signal = None
        trade_signal_weights = {'空仓': 1.0}
        
        day_counter = 0  # 用于再平衡检查频率
        
        for idx, row in signals.iterrows():
            date = row['date']
            day_counter += 1
            
            # 更新冷却期
            for k in cooldown.keys():
                if cooldown[k] > 0:
                    cooldown[k] -= 1
            
            # 【新增】增强风险检查
            risk_exit_triggered = False
            risk_exit_reasons = []
            
            # 检查当前持仓的风险状况
            if current_weights and '空仓' not in current_weights:
                for holding_name, weight in current_weights.items():
                    if weight <= 0:
                        continue
                    
                    # 1. 检查峰值回撤风险
                    risk_level, peak_price, current_price, drawdown_pct = \
                        self.check_peak_drawdown_risk(holding_name, row)
                    
                    if risk_level == 'exit':
                        risk_exit_triggered = True
                        risk_exit_reasons.append(
                            f"{holding_name}峰值回撤{drawdown_pct:.1f}%触发强制退出"
                        )
                        cooldown[holding_name] = self.cooldown_days
                    
                    # 2. 检查动量衰减
                    long_momentum = row.get(f'{holding_name}_momentum', 0)
                    is_decaying, short_mom, decay_ratio = \
                        self.check_momentum_decay(holding_name, row, long_momentum)
                    
                    if is_decaying and risk_level == 'warning':
                        # 同时出现动量衰减和回撤警告，触发退出
                        risk_exit_triggered = True
                        risk_exit_reasons.append(
                            f"{holding_name}动量衰减{decay_ratio:.1f}%且回撤{drawdown_pct:.1f}%"
                        )
                        cooldown[holding_name] = self.cooldown_days
                    
                    # 3. 检查相对强度变化（对于多资产配置）
                    if self.multi_asset and self.enable_relative_strength_check:
                        rank_change_key = f'{holding_name}_rank_change'
                        if rank_change_key in row and not pd.isna(row[rank_change_key]):
                            rank_change = row[rank_change_key]
                            if rank_change > self.rank_drop_threshold:
                                # 排名下降明显，考虑换仓
                                risk_exit_triggered = True
                                risk_exit_reasons.append(
                                    f"{holding_name}排名下降{rank_change}位"
                                )
            
            # 如果触发风险退出，强制生成空仓信号
            if risk_exit_triggered:
                print(f"  🚨 {date.strftime('%Y-%m-%d')} 风险退出触发: {'; '.join(risk_exit_reasons)}")
                new_signal = '空仓'
                new_weights = {'空仓': 1.0}
            else:
                # 正常信号生成（带冷却期过滤）
                new_signal, new_weights = self._apply_cooldown_to_signal(
                    row, cooldown, self.top_n
                )
            
            # 【新增】动态再平衡检查
            if (self.enable_dynamic_rebalance and 
                day_counter % self.rebalance_check_frequency == 0 and
                current_weights and '空仓' not in current_weights):
                
                # 检查当前持仓是否明显弱于最强标的
                ranked_assets = row.get('ranked_assets', [])
                if ranked_assets:
                    best_momentum = ranked_assets[0][1]
                    
                    for holding_name, weight in current_weights.items():
                        if weight <= 0:
                            continue
                        holding_momentum = row.get(f'{holding_name}_adj_momentum', 0)
                        
                        # 如果持仓标的动量明显低于最强标的
                        if best_momentum > 0 and holding_momentum < best_momentum * self.weak_position_threshold:
                            print(f"  ⚖️ {date.strftime('%Y-%m-%d')} 动态再平衡: {holding_name}动量{holding_momentum:.1f}%弱于最强{best_momentum:.1f}%")
                            # 强制触发再平衡（使用当前最优信号）
                            # new_signal 和 new_weights 已经是最新的最优配置
                            break
            
            # 执行交易逻辑（与原策略相同）
            daily_cost = 0
            has_trade_today = (trade_signal is not None and trade_signal != current_position)
            
            # 计算持仓收益
            daily_holding_return = 0
            if current_weights and '空仓' not in current_weights:
                total_return = 0
                for holding_name, weight in current_weights.items():
                    if weight <= 0:
                        continue
                    current_price = row.get(f'{holding_name}_price', None)
                    if current_price and not pd.isna(current_price):
                        # 更新峰值
                        if holding_name not in current_peak_price or current_price > current_peak_price.get(holding_name, 0):
                            current_peak_price[holding_name] = current_price
                        
                        # 计算收益
                        if idx > 0:
                            prev_price = signals.iloc[idx-1].get(f'{holding_name}_price', None)
                            if prev_price and not pd.isna(prev_price) and prev_price > 0:
                                asset_return = (current_price / prev_price - 1)
                                total_return += asset_return * weight
                
                daily_holding_return = total_return
                if not has_trade_today:
                    capital = capital * (1 + daily_holding_return)
            
            # 执行交易
            if has_trade_today:
                print(f"\n📅 {date.strftime('%Y-%m-%d')} 执行交易:")
                
                # 先应用持仓收益
                if daily_holding_return != 0:
                    capital = capital * (1 + daily_holding_return)
                
                # 卖出旧持仓
                if current_weights and '空仓' not in current_weights:
                    for holding_name, weight in current_weights.items():
                        if weight > 0:
                            print(f"  🔴 卖出: {holding_name} (权重: {weight*100:.0f}%)")
                            daily_cost += capital * weight * trading_cost
                
                # 买入新持仓
                capital = capital * (1 - daily_cost / capital)  # 扣除卖出成本
                
                if trade_signal_weights and '空仓' not in trade_signal_weights:
                    for holding_name, weight in trade_signal_weights.items():
                        if weight > 0:
                            buy_price = row.get(f'{holding_name}_price', None)
                            print(f"  🟢 买入: {holding_name} (权重: {weight*100:.0f}%, 价格: {buy_price:.3f})")
                            daily_cost += capital * weight * trading_cost
                            current_buy_price[holding_name] = buy_price
                            current_peak_price[holding_name] = buy_price
                else:
                    current_buy_price = {}
                    current_peak_price = {}
                
                capital = capital * (1 - daily_cost / capital)  # 扣除买入成本
                current_weights = trade_signal_weights.copy()
                current_position = trade_signal
                current_buy_date = date
                
                print(f"  💰 交易成本: {daily_cost:.2f}")
                print(f"  💼 交易后资本: {capital:.2f}")
            
            # 准备下一次交易信号
            trade_signal = new_signal
            trade_signal_weights = new_weights.copy()
            
            # 记录
            portfolio_values.append(capital)
            actual_positions.append(current_position or '空仓')
            trade_costs.append(daily_cost)
            risk_exits.append(1 if risk_exit_triggered else 0)
        
        # 添加到结果
        signals['actual_position'] = actual_positions
        signals['portfolio_value'] = portfolio_values
        signals['trade_cost'] = trade_costs
        signals['risk_exit'] = risk_exits
        signals['daily_return'] = pd.Series(portfolio_values).pct_change()
        
        return signals
    
    def _apply_cooldown_to_signal(self, row, cooldown, top_n):
        """应用冷却期过滤"""
        ranked_assets = row.get('ranked_assets', [])
        filtered = [(name, mom) for name, mom in ranked_assets if cooldown.get(name, 0) == 0]
        
        if self.multi_asset:
            positive = [(n, m) for n, m in filtered if m > 0]
            selected = positive[:top_n]
            if not selected:
                return '空仓', {'空仓': 1.0}
            total_m = sum([m for _, m in selected])
            weights = {n: m / total_m for n, m in selected}
            position_str = ",".join([f"{k}:{round(v*100)}%" for k, v in weights.items()])
            return position_str, weights
        else:
            for name, mom in filtered:
                if mom > 0:
                    return name, {name: 1.0}
            return '空仓', {'空仓': 1.0}
    
    def analyze_performance(self, backtest_results):
        """分析策略表现"""
        # 计算关键指标
        total_return = (backtest_results['portfolio_value'].iloc[-1] / 
                       backtest_results['portfolio_value'].iloc[0] - 1) * 100
        
        # 年化收益率
        days = (backtest_results['date'].iloc[-1] - backtest_results['date'].iloc[0]).days
        years = days / 365.25
        annual_return = (backtest_results['portfolio_value'].iloc[-1] / 
                        backtest_results['portfolio_value'].iloc[0]) ** (1/years) - 1
        
        # 最大回撤
        rolling_max = backtest_results['portfolio_value'].expanding().max()
        drawdown = (backtest_results['portfolio_value'] - rolling_max) / rolling_max
        max_drawdown = drawdown.min()
        
        # 夏普比率
        daily_returns = backtest_results['daily_return'].dropna()
        sharpe_ratio = (daily_returns.mean() / daily_returns.std() * np.sqrt(252) 
                       if daily_returns.std() > 0 else 0)
        
        # 胜率
        win_rate = (daily_returns > 0).mean() * 100
        
        # 交易统计
        total_trade_cost = backtest_results['trade_cost'].sum()
        position_changes = (backtest_results['actual_position'] != 
                          backtest_results['actual_position'].shift(1)).sum()
        
        # 风险退出统计
        risk_exit_count = backtest_results['risk_exit'].sum() if 'risk_exit' in backtest_results else 0
        
        # 交易统计 (Trade Analysis)
        trade_pnl_list = []
        positions = backtest_results['actual_position'].tolist()
        values = backtest_results['portfolio_value'].tolist()
        
        if len(positions) > 0:
            active_trade_entry_val = values[0]
            
            for i in range(1, len(positions)):
                curr_pos = positions[i]
                prev_pos = positions[i-1]
                
                # 如果持仓发生变化 (If position changes)
                if curr_pos != prev_pos:
                    # 获取上一笔交易的退出价值（即当前时刻的组合价值）
                    exit_val = values[i]
                    
                    # 只有当上一笔持仓不是'空仓'且不是'无数据'时，才计算交易盈亏
                    if prev_pos != '空仓' and prev_pos != '无数据':
                        # 计算收益率
                        trade_ret = (exit_val / active_trade_entry_val) - 1
                        trade_pnl_list.append(trade_ret)
                    
                    # 开启新交易，记录基准价值
                    active_trade_entry_val = values[i]
            
            # 处理最后一笔未平仓交易 (Mark-to-market last trade)
            if positions[-1] != '空仓' and positions[-1] != '无数据':
                final_val = values[-1]
                trade_ret = (final_val / active_trade_entry_val) - 1
                trade_pnl_list.append(trade_ret)
        
        # 计算交易统计指标
        trades_series = pd.Series(trade_pnl_list) * 100 # 转换为百分比
        
        if len(trades_series) > 0:
            avg_pnl = trades_series.mean()
            max_pnl = trades_series.max()
            max_loss = trades_series.min()
            
            profitable_trades = trades_series[trades_series > 0]
            losing_trades = trades_series[trades_series <= 0]
            
            win_count = len(profitable_trades)
            loss_count = len(losing_trades)
            
            trade_win_rate = (win_count / len(trades_series)) * 100
            
            avg_win = profitable_trades.mean() if win_count > 0 else 0
            avg_loss = losing_trades.mean() if loss_count > 0 else 0
            
            # 盈亏比: 平均盈利 / abs(平均亏损)
            pnl_ratio = abs(avg_win / avg_loss) if avg_loss != 0 else (float('inf') if avg_win > 0 else 0)
        else:
            avg_pnl = 0
            max_pnl = 0
            max_loss = 0
            win_count = 0
            loss_count = 0
            trade_win_rate = 0
            pnl_ratio = 0

        performance_metrics = {
            '总收益率 (%)': round(total_return, 2),
            '年化收益率 (%)': round(annual_return * 100, 2),
            '最大回撤 (%)': round(max_drawdown * 100, 2),
            '夏普比率': round(sharpe_ratio, 2),
            '胜率 (%)': round(win_rate, 2),
            '调仓次数': position_changes,
            '风险退出次数': int(risk_exit_count),
            '总交易成本': round(total_trade_cost, 2),
            '交易天数': len(backtest_results),
            # 新增指标
            '平均交易盈亏(%)': round(avg_pnl, 2),
            '最大交易盈利(%)': round(max_pnl, 2),
            '最大交易亏损(%)': round(max_loss, 2),
            '交易盈利次数': int(win_count),
            '交易亏损次数': int(loss_count),
            '交易胜率(%)': round(trade_win_rate, 2),
            '盈亏比': round(pnl_ratio, 2)
        }
        
        return performance_metrics


# ===== 使用示例 =====

def compare_strategies(etf_data, lookback_days=13):
    """
    对比原始策略和增强风险管理策略
    """
    print("\n" + "="*80)
    print("📊 策略对比：原始动量策略 vs 增强风险管理策略")
    print("="*80)
    
    # 原始策略（动态导入）
    import importlib.util
    
    spec = importlib.util.spec_from_file_location(
        "momentem_strategy", 
        "momentem_strategy-akshare数据源.py"
    )
    momentem_strategy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(momentem_strategy)
    
    MomentumStrategy = momentem_strategy.MomentumStrategy
    
    print("\n1️⃣ 运行原始动量策略...")
    original_strategy = MomentumStrategy(
        etf_data,
        lookback_days=lookback_days,
        multi_asset=False,
        top_n=2
    )
    original_results = original_strategy.backtest_strategy(
        initial_capital=10000000,
        trading_cost=0.0001
    )
    original_perf = original_strategy.analyze_performance(original_results)
    
    print("\n2️⃣ 运行增强风险管理策略...")
    enhanced_strategy = EnhancedRiskMomentumStrategy(
        etf_data,
        lookback_days=lookback_days,
        multi_asset=False,
        top_n=2,
        # 风险控制参数
        enable_momentum_decay_check=True,
        enable_peak_drawdown_check=True,
        enable_relative_strength_check=True,
        enable_dynamic_rebalance=True,
        peak_drawdown_exit_threshold=0.08,
        weak_position_threshold=0.5
    )
    enhanced_results = enhanced_strategy.backtest_with_enhanced_risk_control(
        initial_capital=10000000,
        trading_cost=0.0001
    )
    enhanced_perf = enhanced_strategy.analyze_performance(enhanced_results)
    
    # 对比结果
    print("\n" + "="*80)
    print("📈 性能对比")
    print("="*80)
    
    comparison = pd.DataFrame({
        '指标': list(original_perf.keys()),
        '原始策略': list(original_perf.values()),
        '增强策略': list(enhanced_perf.values())
    })
    
    # 计算改进幅度
    improvements = []
    for key in original_perf.keys():
        if key in ['总收益率 (%)', '年化收益率 (%)', '夏普比率', '胜率 (%)']:
            if original_perf[key] != 0:
                improvement = ((enhanced_perf[key] - original_perf[key]) / 
                              abs(original_perf[key]) * 100)
                improvements.append(f"{improvement:+.1f}%")
            else:
                improvements.append("N/A")
        elif key in ['最大回撤 (%)']:
            if original_perf[key] != 0:
                improvement = ((enhanced_perf[key] - original_perf[key]) / 
                              abs(original_perf[key]) * 100)
                improvements.append(f"{improvement:+.1f}%")
            else:
                improvements.append("N/A")
        else:
            improvements.append("-")
    
    comparison['改进幅度'] = improvements
    
    print(comparison.to_string(index=False))
    
    # 保存对比结果
    import datetime
    output_file = f'data/strategy_comparison_{datetime.datetime.now().strftime("%Y%m%d_%H%M")}.xlsx'
    with pd.ExcelWriter(output_file) as writer:
        comparison.to_excel(writer, sheet_name='性能对比', index=False)
        original_results.to_excel(writer, sheet_name='原始策略详情', index=False)
        enhanced_results.to_excel(writer, sheet_name='增强策略详情', index=False)
    
    print(f"\n💾 对比结果已保存到: {output_file}")
    
    return original_results, enhanced_results, comparison


# ===== 主执行入口 =====

if __name__ == "__main__":
    """
    直接运行增强风险管理策略
    """
    print("\n" + "="*80)
    print("🚀 增强风险管理动量策略 - 独立运行模式")
    print("="*80)
    
    # 导入数据获取模块
    import importlib.util
    import datetime
    
    spec = importlib.util.spec_from_file_location(
        "momentem_strategy", 
        "momentem_strategy-akshare数据源.py"
    )
    momentem_strategy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(momentem_strategy)
    
    get_all_enhanced_etf_data = momentem_strategy.get_all_enhanced_etf_data
    close_wind = momentem_strategy.close_wind
    
    # 1. 获取数据
    print("\n📊 步骤1: 获取ETF数据...")
    etf_data = get_all_enhanced_etf_data()
    
    if not etf_data or len(etf_data) == 0:
        print("❌ 未能获取ETF数据，程序退出")
        exit(1)
    
    print(f"✅ 成功获取 {len(etf_data)} 个ETF数据")
    print(f"📋 ETF列表: {', '.join(list(etf_data.keys())[:5])}...")
    
    # 2. 创建增强策略实例
    print("\n" + "="*80)
    print("📊 步骤2: 运行增强风险管理策略")
    print("="*80)
    # 配置参数
    config = {
        'lookback_days': 13,                # 动量回看天数
        'multi_asset': False,               # 是否多资产模式
        'top_n': 2,                         # 选择排名前N的资产
        
        # 风险控制参数
        'enable_momentum_decay_check': True, # 开启动量衰减检查
        'short_momentum_days': 4,           # 短期动量回看天数
        'momentum_decay_threshold': -0.5,   # 动量衰减阈值
        
        'enable_peak_drawdown_check': True,  # 开启峰值回撤检查
        'peak_lookback_days': 10,           # 峰值回看天数
        'peak_drawdown_threshold': 0.05,    # 峰值回撤预警阈值
        'peak_drawdown_exit_threshold': 0.1, # 峰值回撤强制退出阈值
        
        'enable_relative_strength_check': True, # 开启相对强度检查
        'rank_drop_threshold': 3,           # 排名下降阈值
        
        'enable_dynamic_rebalance': True,    # 开启动态调仓
        'weak_position_threshold': 0.5,     # 弱势持仓减仓阈值
    }
    
    print("\n⚙️ 策略配置:")
    print(f"   - 动量回看期: {config['lookback_days']} 天")
    print(f"   - 短期动量: {config['short_momentum_days']} 天")
    print(f"   - 峰值回撤警告: {config['peak_drawdown_threshold']*100}%")
    print(f"   - 峰值回撤退出: {config['peak_drawdown_exit_threshold']*100}%")
    print(f"   - 动量衰减阈值: {config['momentum_decay_threshold']}%")
    print(f"   - 相对强度阈值: {config['weak_position_threshold']*100}%")
    
    # 创建策略
    strategy = EnhancedRiskMomentumStrategy(etf_data, **config)
    
    # 【新增】设置回测日期范围
    backtest_start_date = '2024-01-01'  # 回测开始日期，格式：'YYYY-MM-DD'
    backtest_end_date = None             # 回测结束日期，None表示到最新数据
    
    print(f"\n📅 回测日期范围:")
    print(f"   - 开始日期: {backtest_start_date}")
    print(f"   - 结束日期: {backtest_end_date if backtest_end_date else '最新数据'}")
    
    # 3. 运行回测
    print("\n🔄 开始回测...")
    results = strategy.backtest_with_enhanced_risk_control(
        initial_capital=10000000,
        trading_cost=0.0001,
        start_date=backtest_start_date,  # 传递开始日期
        end_date=backtest_end_date        # 传递结束日期
    )
    
    # 4. 分析表现
    print("\n" + "="*80)
    print("📈 步骤3: 策略表现分析")
    print("="*80)
    
    performance = strategy.analyze_performance(results)
    
    print(f"\n📊 策略表现分析:")
    print(f"   总收益率 (%): {performance['总收益率 (%)']}")
    print(f"   年化收益率 (%): {performance['年化收益率 (%)']}")
    print(f"   最大回撤 (%): {performance['最大回撤 (%)']}")
    print(f"   夏普比率: {performance['夏普比率']}")
    print(f"   胜率 (%): {performance['胜率 (%)']}")
    print(f"   调仓次数: {performance['调仓次数']}")
    print(f"   总交易成本: {performance['总交易成本']:.2f}")
    print(f"   交易天数: {performance['交易天数']}")
    print(f"   平均交易盈亏(%): {performance['平均交易盈亏(%)']}")
    print(f"   最大交易盈利(%): {performance['最大交易盈利(%)']}")
    print(f"   最大交易亏损(%): {performance['最大交易亏损(%)']}")
    print(f"   交易盈利次数: {performance['交易盈利次数']}")
    print(f"   交易亏损次数: {performance['交易亏损次数']}")
    print(f"   交易胜率(%): {performance['交易胜率(%)']}")
    print(f"   盈亏比: {performance['盈亏比']}")
    
    # 5. 风险事件分析
    print("\n" + "="*80)
    print("🛡️ 步骤4: 风险控制事件分析")
    print("="*80)
    
    if 'risk_exit' in results.columns:
        risk_exits = results[results['risk_exit'] == 1]
        print(f"\n🚨 触发风险退出: {len(risk_exits)} 次")
        
        if len(risk_exits) > 0:
            print("\n最近10次风险退出事件:")
            print("-" * 80)
            for idx, row in risk_exits.tail(10).iterrows():
                date = row['date'].strftime('%Y-%m-%d')
                position = row.get('actual_position', '未知')
                value = row.get('portfolio_value', 0)
                print(f"  📅 {date} - 退出持仓: {position:15s} | 组合价值: {value:>12,.0f}")
    
    # 分析动量衰减
    decay_columns = [col for col in results.columns if '_momentum_decay' in col]
    if decay_columns:
        print(f"\n📉 动量衰减警告统计:")
        for col in decay_columns[:5]:  # 只显示前5个
            asset_name = col.replace('_momentum_decay', '')
            decay_count = results[col].sum() if not results[col].isna().all() else 0
            if decay_count > 0:
                print(f"   {asset_name}: {int(decay_count)} 次")
    
    # 分析峰值回撤
    warning_columns = [col for col in results.columns if '_peak_drawdown_warning' in col]
    if warning_columns:
        print(f"\n⚠️ 峰值回撤警告统计:")
        for col in warning_columns[:5]:  # 只显示前5个
            asset_name = col.replace('_peak_drawdown_warning', '')
            warning_count = results[col].sum() if not results[col].isna().all() else 0
            if warning_count > 0:
                print(f"   {asset_name}: {int(warning_count)} 次")
    
    # 6. 最近交易记录
    print("\n" + "="*80)
    print("📅 最近20天的交易信号:")
    
    recent = results.tail(20)
    # Header format
    print(f"        {'日期':<10} {'信号':<8}   {'实际持仓':<8}   {'动量(%)':<12} {'组合价值':<15}")
    
    for idx, row in recent.iterrows():
        date_str = row['date'].strftime('%Y-%m-%d')
        
        # 处理信号显示
        signal = row['position'] if isinstance(row['position'], str) else str(row['position'])
        # 如果是单一资产，去掉可能存在的权重信息（虽然目前逻辑单资产没权重后缀，但以防万一）
        signal = signal.split(':')[0].split(',')[0]
        
        # 处理实际持仓显示
        actual = row['actual_position'] if isinstance(row['actual_position'], str) else str(row['actual_position'])
        actual = actual.split(':')[0].split(',')[0]
        
        momentum = row['best_momentum']
        value = row['portfolio_value']
        
        # 动量格式化
        if pd.notna(momentum):
            mom_str = f"{momentum:.6f}"
        else:
            mom_str = "nan"
            
        print(f"{date_str:<12} {signal:>8} {actual:>8} {mom_str:>12} {value:>.6e}")
    
    # 7. 保存结果
    print("\n" + "="*80)
    print("💾 步骤6: 保存回测结果")
    print("="*80)
    
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M")
    output_file = f'data/enhanced_strategy_results_{timestamp}.xlsx'
    
    # 创建详细的Excel报告
    with pd.ExcelWriter(output_file, engine='openpyxl') as writer:
        # 性能指标
        perf_df = pd.DataFrame([performance])
        perf_df.to_excel(writer, sheet_name='性能指标', index=False)
        
        # 完整回测结果
        results.to_excel(writer, sheet_name='回测详情', index=False)
        
        # 风险退出事件
        if len(risk_exits) > 0:
            risk_exits.to_excel(writer, sheet_name='风险退出事件', index=False)
        
        # 最近交易
        recent.to_excel(writer, sheet_name='最近交易', index=False)
    
    print(f"\n✅ 回测结果已保存到: {output_file}")
    print(f"   包含以下工作表:")
    print(f"   - 性能指标: 策略核心表现指标")
    print(f"   - 回测详情: 完整的逐日回测记录")
    if len(risk_exits) > 0:
        print(f"   - 风险退出事件: 所有风险控制触发记录")
    print(f"   - 最近交易: 最近20天的交易情况")
    
    # 8. 生成总结
    print("\n" + "="*80)
    print("📝 策略运行总结")
    print("="*80)
    
    total_days = performance['交易天数']
    total_trades = performance['调仓次数']
    risk_exits_count = performance['风险退出次数']
    
    print(f"\n📊 执行情况:")
    print(f"   - 回测周期: {total_days} 个交易日")
    print(f"   - 总调仓次数: {total_trades} 次")
    print(f"   - 平均调仓频率: {total_trades/total_days*100:.1f}% (每{total_days/max(total_trades,1):.1f}天一次)")
    print(f"   - 风险控制介入: {risk_exits_count} 次 ({risk_exits_count/max(total_trades,1)*100:.1f}%的调仓由风险控制触发)")
    
    print(f"\n💰 收益表现:")
    print(f"   - 初始资金: 10,000,000")
    print(f"   - 最终价值: {results['portfolio_value'].iloc[-1]:,.0f}")
    print(f"   - 绝对收益: {results['portfolio_value'].iloc[-1] - 10000000:,.0f}")
    
    print(f"\n🎯 风险控制效果:")
    if risk_exits_count > 0:
        print(f"   ✅ 风险控制机制有效介入 {risk_exits_count} 次")
        print(f"   ✅ 帮助策略避免了潜在的更大回撤")
    else:
        print(f"   ℹ️ 回测期间未触发风险退出")
        print(f"   ℹ️ 这可能说明市场趋势较好，或参数设置较为宽松")
    
    # 关闭Wind连接
    print("\n🔌 关闭数据连接...")
    close_wind()
    
    print("\n" + "="*80)
    print("✅ 增强风险管理策略运行完成！")
    print("="*80)
    print(f"\n💡 建议:")
    print(f"   1. 查看生成的Excel文件了解详细结果")
    print(f"   2. 如需调整风控参数，请修改代码中的config字典")
    print(f"   3. 如需对比原始策略，请运行: python quick_compare.py")
    print()
