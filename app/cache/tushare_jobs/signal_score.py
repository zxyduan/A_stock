#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""阶段 2 通用评分函数（三引擎共用）。

实现 05 开发方案第三节：条件先在维度内聚合为命中度，再按维度权重加权；
覆盖率按有效条件权重占比计算，并据此施加标签惩罚。S7 等排除项不在 dimensions_cfg
内，天然不进 score 与 coverage。
"""
import signal_config as cfg


def decide_label(score, coverage):
    """按覆盖率惩罚决定标签（阈值取自 signal_config）。"""
    if score is None or coverage < cfg.COVERAGE_MIN:
        return cfg.LABEL_INSUFFICIENT
    if coverage < cfg.COVERAGE_FULL:
        # 覆盖率 0.50–0.70：最高只能"观察"
        return cfg.LABEL_OBSERVE if score >= 50 else cfg.LABEL_AVOID
    if score >= cfg.SCORE_WATCH:
        return cfg.LABEL_WATCH
    return cfg.LABEL_OBSERVE if score >= 50 else cfg.LABEL_AVOID


def score_layer(hit, valid, dimensions_cfg):
    """计算单层信号的得分/覆盖率/标签/命中编号。

    参数：
      hit/valid: {条件id: bool}，分别表示命中、有效（样本足够）
      dimensions_cfg: {维度名: ([条件id], 维度权重)}
    返回：(score, coverage, label, hit_flags)
    """
    weighted_num = 0.0    # Σ 维度命中度 × 维度权重
    valid_dim_w = 0.0     # 有效维度权重和
    total_cond_w = 0.0    # 全部条件权重
    valid_cond_w = 0.0    # 有效条件权重
    flags = []

    for _dim, (conds, dim_w) in dimensions_cfg.items():
        cond_w = cfg.condition_weights(conds)
        d_valid = 0.0
        d_hit = 0.0
        for c in conds:
            w = cond_w[c]
            total_cond_w += w
            if valid.get(c):
                d_valid += w
                valid_cond_w += w
                if hit.get(c):
                    d_hit += w
                    flags.append(c)
        if d_valid > 0:
            degree = d_hit / d_valid
            weighted_num += degree * dim_w
            valid_dim_w += dim_w

    score = (weighted_num / valid_dim_w * 100.0) if valid_dim_w > 0 else None
    coverage = valid_cond_w / total_cond_w if total_cond_w > 0 else 0.0
    label = decide_label(score, coverage)
    return score, coverage, label, ",".join(flags)
