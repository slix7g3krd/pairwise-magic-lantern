# pairwise-magic-lantern

## 领域

游戏、图形与多媒体

## 主题

幻灯机的推片行程与光路色温

## 说明

推片按机械行程同步、调焦按片框厚度重算、色温按照度时长补偿。

初始状态下 `graphics/magiclantern.py` 中所有函数抛出 `NotImplementedError`，测试全部失败。
修复实现后运行：

```bash
python -m pytest -q
```

期望全部通过。
