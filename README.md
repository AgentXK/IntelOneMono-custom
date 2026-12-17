# IntelOneMono-custom

基于 [Intel One Mono 1.5.0](https://github.com/intel/intel-one-mono/releases/tag/V1.5.0) 的非官方字体修改。这个仓库提供本地构建脚本、静态对比图和验证报告，不提供字体二进制下载。

## 修改内容

- 所有样式的 x-height 增加 25 个设计单位，保留原有字重之间的差异。Regular 和 Italic 从 465 增至 490（UPM 1000）。
- 小写 `s` 和以它为基形的重音字母保留原版的中段粗细；大写 `S` 的轮廓不变。
- 保留原版 **1.38 em** 行高、等宽字宽和框线、方块、Powerline 轮廓。
- 使用上游原生 TrueType UFO 和 OpenType 特性源构建，保留二次曲线和复合字形。用 Microsoft VTT 重新编译上游手工 hinting，并更新 x-height 的像素对齐。输出 8 个 TTF 和一个含全部样式的 TTC。

![原版与修改版字形和代码排版对比](Comparison.png)

## 本地构建

1. 在仓库根目录获取上游 V1.5.0 源文件：

   ```sh
   git clone --depth 1 --branch V1.5.0 https://github.com/intel/intel-one-mono.git upstream
   ```

2. 使用 Python 3.11 或更新版本构建并验证。脚本用 `ufo2ft` 写入原生二次轮廓、用 Adobe AFDKO 的 `makeotf` 发布模式编译布局，再用 Microsoft `vttcompilepy` 编译手工指令。无需安装 RoboFont。

   ```sh
   python3 -m venv .venv
   source .venv/bin/activate
   python -m pip install -r requirements.txt
   python tools/build_font.py
   python tools/validate_fonts.py
   ```

3. 本地安装时，选择 `fonts/` 中的 TTF **或** `collection/IntelOneMono.ttc`，不要同时安装。修改版与原版使用相同的内部字体名，也不建议同时安装。

可选：运行 `python tools/make_specimen.py` 重新生成对比图和带内嵌字体的离线预览。当前构建及原生 hinting 验证见 [Build-info.json](Build-info.json) 和 [Validation.json](Validation.json)；[Line-height-check.json](Line-height-check.json) 记录此前 1.504 版的行高调整。

## 许可证

原版字体作者见 [AUTHORS.txt](AUTHORS.txt)。字体软件采用 [SIL Open Font License 1.1](OFL.txt)。`Intel` 是保留字体名；保留原名的本地构建产物及内嵌字体的 HTML 预览不随本仓库分发。
