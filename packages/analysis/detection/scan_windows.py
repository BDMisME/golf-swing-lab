"""候選片段時間區間的合併與重疊量。"""

def compute_time_iou(a_start: int, a_end: int, b_start: int, b_end: int) -> float:
    """計算兩個時間區間 [a_start, a_end] 與 [b_start, b_end] 之交集聯集比 (IoU)。"""
    inter = max(0, min(a_end, b_end) - max(a_start, b_start))
    if inter <= 0:
        return 0.0
    union = max(a_end, b_end) - min(a_start, b_start)
    return float(inter) / float(max(1, union))


def merge_overlapping_windows(
    windows: list[tuple[int, int]],
    iou_threshold: float = 0.20,
    min_gap_ms: int = 400,
) -> list[tuple[int, int]]:
    """合併重疊或間距過短之揮桿候選視窗，避免從空揮到正式揮桿重複計數。"""
    if not windows:
        return []
    sorted_wins = sorted(windows, key=lambda w: (w[0], w[1]))
    merged: list[tuple[int, int]] = [sorted_wins[0]]
    for start_ms, end_ms in sorted_wins[1:]:
        prev_start, prev_end = merged[-1]
        iou = compute_time_iou(prev_start, prev_end, start_ms, end_ms)
        if iou >= iou_threshold or (start_ms - prev_end) <= min_gap_ms:
            # 若合併後總長度仍小於 6.0 秒則合併；否則視為兩次連續獨立揮桿
            if (max(prev_end, end_ms) - min(prev_start, start_ms)) <= 6000:
                merged[-1] = (min(prev_start, start_ms), max(prev_end, end_ms))
            else:
                merged.append((start_ms, end_ms))
        else:
            merged.append((start_ms, end_ms))
    return merged
