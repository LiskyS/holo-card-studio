# 全息闪卡工坊

在该目录运行以下命令。服务会打开浏览器，并在终端打印实际使用的本机地址。Windows 也可以双击 `start.cmd` 启动。

```powershell
python -m pip install -r requirements.txt
python app.py --open
```

生成 GIF 时请保留启动窗口。直接打开 `index.html` 可以查看示例，需要通过 `start.cmd` 打开的本机网页才能生成 GIF。重启后端口可能改变，请使用启动脚本新打开的标签页。

选择或拖入一张原图，点击「裁切图片」，在预览上拖框选出要保留的区域，也可以展开「按像素调整」精确设置位置和尺寸。点击「应用裁切」后，渲染器会从原图提取该区域。要恢复原图，打开裁切工具并选择「选整张图」，再点「应用裁切」。GIF 画布宽度为 460 px，高度根据卡面比例调整。

按需选择底纹、金属和亮点效果，再点击「生成闪卡」。进度条会显示帧渲染和 GIF 编码进度，完成后可预览动图并下载。网页只在本机接收图片，处理过程中使用内存。

支持 JPEG、PNG、WebP、GIF、BMP、TIFF 等 Pillow 可解码的图片，每张上限为 20 MB 和 3200 万像素。读取多帧图片时使用首帧，按 EXIF 方向摆正。透明区域以深色卡底填充。圆角、反光、透视缩放和 GIF 的 256 色会改变导出像素，原始文件保持不变。

也可以直接使用命令行导出。

```powershell
python renderer.py "我的原图.png" "全息闪卡.gif"
python renderer.py demo.png demo.gif --style cosmos --metal violet --glow pulse
```

随项目提供的 `demo.png` 是程序绘制的几何测试卡，`demo.gif` 是渲染示例。
