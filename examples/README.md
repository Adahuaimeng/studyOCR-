# 示例工具

[ir_to_html.py](ir_to_html.py) 将 v2.0.0 导出的结构化 JSON 文档转换为可在浏览器离线打开的 HTML。需要 Python 3.10 或更新版本。先用软件导出 Markdown 和 JSON，并保留同目录的 `assets/`。

```powershell
python examples/ir_to_html.py .\document.json --output .\preview.html
```

历史实拍回归的获取与运行方式见 [测试说明](../tests/README.md)。
