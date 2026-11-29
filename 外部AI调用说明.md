# 外部 AI Agent 调用说明

能在本机运行命令并访问图片的 Agent，可以用和桌面软件相同的 OCR 引擎。处理图片时无需打开桌面窗口，也无需填写软件内的联网 AI 设置。模型与依赖准备完成后，识别和导出可离线运行。

## 识别一次并保存结果

在软件目录打开 PowerShell，将示例里的图片名换成你的图片路径。免安装版使用 `ocr-cli.exe`。从源码运行时，将下方 `$ocr` 改成 `".\ocr-cli.bat"`。

以下命令会将结果同时写入终端和 UTF-8 JSON，并生成可编辑工作稿。

```powershell
$ocr = ".\ocr-cli.exe"
& $ocr recognize ".\印刷体.jpg" --project ".\识别工作稿.ocrproj" --json ".\识别结果.json"
```

- `recognize` 可以按顺序传入多张图片。用 `--mode mixed` 识别混排，`general` 通用识别，`handwriting` 手写增强。默认混排。只有混排模式会尝试区分同页的印刷体和手写体。
- 单图可加 `--region LEFT TOP RIGHT BOTTOM` 只识别指定区域。坐标按照片方向转正后的像素填写，原点在左上角，右、下边界不包含在选区内。
- 在支持方向与质量检查的新版中，加 `--rotation auto` 可自动判断内容方向。旧调用默认 `keep`，保持 EXIF 处理后的方向。也可用 `90`、`180` 或 `270` 明确指定顺时针角度。识别前指定选区时，坐标仍以 EXIF 处理后、额外旋转前的图片为准。
- 只需要读文字或坐标时可省略 `--project`。需要继续修改、保留图表或导出时请保存工作稿。工作稿包含原图，即使本次只识别了选区。
- Agent 已有桌面软件保存的工作稿时，可以直接读取识别结果。

```powershell
& $ocr inspect ".\识别工作稿.ocrproj" --json ".\已有结果.json"
```

## 读取 JSON

根对象的 `schema_version` 当前为 1。`pages` 按输入顺序排列，每页含 `page_id`、文件名 `name`、宽高和 `scan_area`。工作稿中未经识别的页，`scan_area` 为 `null`。

- `lines` 按软件的阅读顺序排列，包含 `line_id`、`text`、`kind`、`confidence` 和 `bounds`。
- `kind` 可为 `printed`（印刷体）、`handwritten`（手写体）、`review`（待确认）或 `omit`（不导出）。`confidence` 是原识别值，校对后仍保留供参考。
- `bounds`、`scan_area` 和 `figure_regions` 使用 `[左, 上, 右, 下]`，均为转正后原图的像素坐标。选区内的文字坐标已经换算回原图坐标。
- `figure_regions` 提供导出时可用的图表区域。`objects` 提供工作稿里已经确认的原生表格和公式。附加 `--no-figures` 可以只跳过自动图表检测。
- `layout.gutter_x` 是两栏间空隙在原图中的横坐标。单栏页为 `null`。`layout.bands` 按从上到下的顺序列出各区段的栏数。`lines` 和 `blocks` 均按阅读顺序排列。块的 `band` 和 `column` 从 0 开始，跨栏块或单栏页的 `column` 为 `null`。
- `blocks` 通过 `line_ids` 引用原始识别行，包含标题、段落、题号、小问、选项、公式和图注的语义角色。继续用原有 `line_id` 调用 `edit`。文字类别保留在行的 `kind` 字段。
- `figure_assets` 提供截图类型、框选来源和关联图注的行 ID。公式与表格截图的 `role` 分别为 `formula_crop` 和 `table_crop`，未能细分的截图为 `figure`。原生表格和公式仍通过 `objects` 交接。
- `text_counts` 记录各文字类别的总量、纳入量和排除量。`inspect` 按全部可用文字统计。`export` 按所选内容范围和 `--text-kind` 统计分类结果，图表截图内的文字由裁切处理。
- `structure_review` 提供待核对的公式与表格，字段包括原图 `bounds`、`format`、`kind`、草稿 `value`、`method` 和 `reason`。空 `value` 表示只能依据原图录入；其他草稿也须逐项核对。
- 确定整张图都是印刷体时，可在 `recognize` 或 `retry` 中明确传入 `--assume-printed`，将本次识别行标为印刷体。

已识别工作稿中的图表和公式截图可独立导出。先准备一个输出文件夹，命令会返回每张截图的页码位置、路径和关联的图注行。

```powershell
& $ocr figures ".\识别工作稿.ocrproj" --output-dir ".\截图"
```

已核对的对象可通过 `confirm-objects` 写入新工作稿。每项使用 `inspect` 返回的 `page_id` 和对应转正后原图坐标。格式为 `原生公式`、`正文与行内公式` 或 `可编辑表格`。下面是行内公式的确认文件样例。

```json
{
  "schema_version": 1,
  "objects": [
    {
      "page_id": "从 inspect 取得的页面 ID",
      "bounds": [120, 200, 510, 246],
      "format": "正文与行内公式",
      "kind": "printed",
      "value": "求证：$x_{1}+x_{2}>2$。"
    }
  ]
}
```

```powershell
& $ocr confirm-objects ".\识别工作稿.ocrproj" --objects ".\确认对象.json" --output ".\公式与表格已确认.ocrproj"
```

可用 `--layout handout` 导出 A4 单栏讲义。可分别加 `--cover` 和 `--contents`，用 `--title` 设置讲义标题。旧调用继续使用贴近原图的布局，`--pdf-style photo` 生成照片留档版。装有 LibreOffice 时，`--pdf-engine word` 可用 Word 文档转换出同版 PDF。

```powershell
& $ocr export ".\识别工作稿.ocrproj" --layout handout --title "数学复习讲义" --cover --contents --docx ".\讲义.docx" --pdf ".\讲义.pdf"
```

导出的 JSON 在 `layout_checks` 中按文件类型给出执行的检查、已核验的页数和问题列表。问题可能包含输出页码、来源页面 ID 和原图像素框，具体以实际执行的检查为准。
- 新版页面含 `orientation.clockwise`、`orientation.input_size`、`input_scan_area` 和文字的 `input_bounds`。原有 `bounds` 等字段对应工作稿中的当前图像，`input_*` 对应应用额外旋转前的 EXIF 校正图像。旧工作稿的参考图像以其保存时的图片为准。
- `quality` 区分 `ok`、`blank`、`no_text`、`low_quality`、`direction_uncertain` 等状态，附原因和建议。整批处理中需要复核的页列在顶层 `warnings`。有警告仍可成功返回 JSON，调用方可据此决定是否继续导出。

只重试某一页时，例如第 2 页需要再旋转 180°，使用：

~~~powershell
& $ocr retry ".\识别工作稿.ocrproj" --page 2 --rotation 180 --output ".\重试后.ocrproj"
~~~

`retry` 重识别指定页的整图，角度相对于工作稿当前页面。原工作稿保留，其他页可复用原识别结果。若该页文字已校对，建议先核对新旧结果再使用新工作稿。

## 校对并导出文档

Agent 可按识别结果修订文字或类别。把以下 JSON 保存为 `修改.json`，将示例里的 `line_id` 换成结果中的完整值。每项可提供 `text`、`kind`，也可以两项都提供。

```json
{
  "schema_version": 1,
  "edits": [
    {"line_id": "替换为结果里的完整ID", "text": "校对后的文字", "kind": "printed"}
  ]
}
```

```powershell
& $ocr edit ".\识别工作稿.ocrproj" --edits ".\修改.json" --output ".\校对后.ocrproj"
& $ocr export ".\校对后.ocrproj" --docx ".\整理结果.docx" --pdf ".\整理结果.pdf"
```

- 校对保留原文字框和图表位置。修改过的文字块会获得新 `line_id`，下一轮请使用最新 JSON。过期或未知的 ID 会使整批修改失败。
- `export` 也可以直接使用原工作稿。可只导出 Word 或 PDF。PDF 默认白底黑字，`--pdf-style photo` 生成照片版。加 `--text-kind printed` 或 `--text-kind handwritten` 可按类别导出。
- 默认按工作稿的识别页导出。工作稿已有错题集时，可用 `--scope collection` 导出保存的选题快照。编辑原页文字后，原有选题快照仍使用收录时保存的内容。
- 编辑后的工作稿可以在桌面软件里继续校对。Word 和 PDF 可作为 Agent 后续文档编辑的输入。

## 给调用方

调用成功时，退出码为 0，标准输出是一份 UTF-8 JSON。处理失败时，错误写到标准错误并返回非零退出码。模型初始化或诊断日志也写到标准错误。输出文件请放在已经存在的目录里，并使用新文件名。

在其他工作目录调用时，将 `$ocr` 设为可执行文件或启动脚本的绝对路径。相对输入和输出路径以调用方的当前目录为准。可通过 `& $ocr --help` 或 `& $ocr recognize --help` 查看参数。

## 批量恢复与照片分享版

- 为 `recognize` 或 `retry` 添加 `--progress` 可以查看逐页进度。进度写入标准错误，标准输出仍是一份 JSON。
- `retry --unfinished --output 新工作稿.ocrproj` 仅处理未识别页和失败页。结果的 `retry_summary` 包含处理数量和逐页失败详情。
- 用 `export --pdf-style photo --pdf-dpi 150` 生成照片分享版。省略 `--pdf-dpi` 时保留原分辨率。新版能读取旧版工作稿。包含去重图片引用或新增对象格式的工作稿需要新版读取。

### 文件夹批任务

```powershell
& $ocr batch preflight '.\题页' --recursive
& $ocr batch init '.\题页' --recursive --job '.\任务.ocrbatch'
& $ocr batch run '.\任务.ocrbatch' --progress
& $ocr batch status '.\任务.ocrbatch'
& $ocr batch run '.\任务.ocrbatch' --failed-only --item 4
& $ocr batch project '.\任务.ocrbatch' --output '.\首批.ocrproj'
& $ocr batch update '.\任务.ocrbatch'
& $ocr batch run '.\任务.ocrbatch'
& $ocr batch project '.\任务.ocrbatch' --base '.\已校对.ocrproj' --output '.\增量合并.ocrproj'
```

- `preflight` 给出文件的相对路径、像素尺寸、重复来源或失败原因。默认检查当前文件夹，`--recursive` 包含子文件夹。批任务按解析后的 RGB 像素跳过相同图片，`init --keep-duplicates` 可改为保留并标记。不同目录中的同名图片按相对路径各自排队。
- `run` 每页独立提交。进程退出后再次运行即可处理待办项。正在处理但尚未提交的页会从该页开始。用 `--failed-only` 重试失败队列，可重复传 `--item` 指定编号。读取 `counts.failed` 或逐项 `status` 判断有没有失败页。单页失败会记录原因，批命令完成时仍返回退出码 0。
- `update` 仅追加新路径。已完成文件的内容变化会记录在审计里，先前结果保留。需要把变化后的文件另识为新页时，可换个相对文件名再执行 `update`。修复原失败路径后直接重试即可。
- `status` 输出每项状态、已提交的尝试次数、完成页 ID 和 UTC 审计事件。`project` 将成功页写入新的工作稿，使用 `--base` 时按页 ID 保留旧稿中的文字校对、结构和选页，只追加缺少的成功页。可以接着用 `export` 生成 Word 或 PDF。
- `.ocrbatch` 含识别数据及来源目录，供本机续跑。跨目录整理或分享时可使用另存的 `.ocrproj`。批任务逐页保存，单份工作稿仍有 200 页和 2.5 亿像素上限。更大的任务用分册命令输出。

### 大批次分册

```powershell
& $ocr batch volumes '.\任务.ocrbatch' --output '.\分册工作稿' --pages-per-volume 35
& $ocr batch volumes '.\任务.ocrbatch' --output '.\分册照片PDF' --format pdf
& $ocr batch volumes '.\任务.ocrbatch' --output '.\分册重建PDF' --format pdf --pdf-style clean
& $ocr batch volumes '.\任务.ocrbatch' --output '.\分册Word' --format docx
```

- 输出目录必须是新目录。程序按原队列顺序逐册读取成功页，默认每册最多 25 个来源页，像素目标为 4,800 万。可用 `--pixels-per-volume` 调整。单页超过像素目标时单独成册，并继续遵守工作稿的像素上限。
- `manifest.json` 记录分册时的批任务状态、审计事件、各册文件名和每个成功页的 `output.source_position`。该字段表示该册内的来源序号，Word 和重建 PDF 重新排版后，物理页码可能不同。待处理页、失败页和已跳过的重复项在清单中保留状态，可在原批任务继续处理。
- 照片 PDF 保留空白页和没有文字的来源。若 Word 或重建 PDF 中有页缺少可重建内容，本次分册停止并给出页名，已生成的临时册随本次导出一起撤回。可改用照片 PDF，或通过分册工作稿校对后导出。

讲义的 `blocks[].role` 可包含 `list_item`（编号知识点）与 `callout_label`（栏目提示）。正文的源行和 `line_id` 校对协议保持兼容。桌面为页面设置的讲义标题随工作稿提供给导出器。按类别导出导致大量文字被排除时，`layout_checks` 给出 `content_filtered`，包含纳入、排除行数及因筛选而省略的来源。照片 PDF 保留原图。

`inspect --document-flow` 可在原有 JSON v1 结果后附加 A4 讲义文档流。行内片段按正文读取顺序列出，并使用原图 `bounds` 和现有 `line_ids` 定位来源。状态 `confirmed` 表示已核对且有可编辑的公式结构，`text_only` 表示目前作为可搜索文字，`needs_review` 表示待对照原图，`text` 表示普通正文。识别置信度是源 OCR 行的分数。一个确认选区包含多段时，片段共用该选区坐标。

### 追溯校对和文档来源

桌面导入的扫描页可带 `pdf_origin`，包括本次导入的文档 ID、原 PDF 页号和渲染 DPI。`preprocessing` 描述页面设定的下次识别前处理。`split_origin` 给出拆分页与整张出处的坐标关系。`active_document_order` 列出当前用于普通批量识别、文档流和导出的页面。默认 JSON 仍含工作稿里的所有页，可按该顺序字段选择当前使用的版本。

`inspect --source-map` 附加 `source_map`，提供页面、错题选区和已保存的自选导出顺序。默认 JSON v1 结构照常可用。

`inspect --questions` 会附加工作稿中已保存的 `questions`。每题含 `id`、`label`、人工处理标志 `manual` 和有序 `parts`。区域使用 `page_id`、`bounds` 与 `role`（`stem`、`option`、`answer`、`analysis`、`figure`）。`bounds` 是 EXIF 校正后、软件旋转前的对应页面像素坐标，与该来源页的 `input_bounds` 同一坐标系。派生拆分页的坐标以该子页为起点，可通过 `--source-map` 查询父页与切线。旧稿或尚未保存分区时返回空数组。

题干或选项在桌面校订了练习正文时，区域会带可选的 `worksheet_text`。生成学生、教师练习时用该文字重建对应区域，原图和 OCR 仍可在工作稿中追溯。

`inspect --notebook` 按工作稿内的显示顺序附加 `notebook`。条目类型 `kind` 为 `question`（错题）或 `note`（手写笔记），整理方式 `mode` 为 `transcript`、`image` 或 `index`。`subject`、`chapter`、`topics` 对应学科、章节和知识点。`transcript` 字段携带已保存的转写正文，`sources` 使用与题目分区相同的页面坐标。从题目分区收录时，`question_id` 记录收录时的题目 ID，`sources` 保留该次收录的原图位置。可和 `--source-map` 一起使用。

将已人工确认的原生、行内及表格公式导出为 UTF-8 片段时，可使用 `formulas`。跟随已保存的自选页序时加 `--scope custom`。返回的 JSON 给出公式个数和输出文件位置。

```powershell
& $ocr formulas .\练习.ocrproj --latex .\公式.tex
```

## 建立和查询可搜索归档

`archive create` 接受一份 PDF 或单张图片，生成 `.ocrarchive`。`archive search` 返回 1 起算的 `page`，以及定位原页行的 `text` 和 `bounds`。坐标是原页渲染像素，起点为左上角。`archive original` 和 `archive pdf` 在校验 SHA-256 后写入新的文件名。

```powershell
& $ocr archive create .\扫描合同.pdf --output .\合同.ocrarchive
& $ocr archive search .\合同.ocrarchive 采购
& $ocr archive original .\合同.ocrarchive --output .\恢复原件.pdf
& $ocr archive pdf .\合同.ocrarchive --output .\合同_可搜索.pdf
```

```powershell
& $ocr archive fields .\合同.ocrarchive
& $ocr archive fields .\合同.ocrarchive --kind amount
& $ocr archive clauses .\合同.ocrarchive
```

`archive fields` 可按 `amount`、`date`、`currency`、`unit`、`buyer` 或 `supplier` 筛选。输出的 `candidates` 及 `confirmed` 各自包含字段值、标识、页码、像素矩形及证据行文本。金额值为十进制字符串，日期采用 `YYYY-MM-DD`，币种采用三字母代码。候选的 `note` 会提示已检测到的金额冲突。自动处理时可优先使用 `confirmed`，遇到已标记冲突的候选可让用户核对对应原页。人工确认来自桌面保存的同名 `.ocrfields.json`，由归档内容的校验值关联。

`archive clauses` 输出按页序排列的条款标题、层级、页码和像素矩形。归档像素坐标均从原页左上角起算。

```powershell
& $ocr archive tables .\工程清单.ocrarchive --page 3 --page 4 --xlsx .\工程清单.xlsx
& $ocr archive tables .\工程清单.ocrarchive --page 3 --table 1 --csv .\第3页表1.csv
& $ocr archive tables .\扫描件.ocrarchive --page 1 --rotation 270 --ocr
```

`archive tables` 从归档原件读取有框表格。可省略输出文件参数只取 JSON。页码、表序号、单元格行号和列号均从 1 起算。每个单元格包括文本、`rowspan`、`colspan` 和归档原页的像素矩形。旋转角度按顺时针计，坐标仍对应原件。扫描件的输出附带复核提示。CSV 的合并格仅保留左上格内容，可能被电子表格程序执行的文本会加单引号。JSON 里的 `text` 保存识别原值。

## 生成脱敏分享 PDF

```powershell
& $ocr archive redact .\合同.ocrarchive --regions .\标注.json --output .\脱敏分享副本.pdf
```

标注文件需要包含 `archive create` 返回的原件 SHA-256，以及从 1 起算的页码和该页的像素框。像素框格式为左、上、右、下，右侧和下侧坐标为区域外沿。可以用 `archive search` 返回的证据行坐标帮助定位，再确认原页上的完整范围。

```json
{
  "original_sha256": "在这里写入归档原件的完整 SHA-256",
  "regions": [
    {"page": 1, "bounds": [72, 222, 535, 299]}
  ]
}
```

输出 JSON 给出副本路径、总页数、已标记页数和区域数。错误的哈希、页码或边界会阻止导出。分享 PDF 通过结构和图像校验后才写入新位置。它保留所有页，清除整份副本的文字层和交互对象。未标记的可见内容继续保留。

## 获取长文档结构

```powershell
& $ocr archive structure .\论文.ocrarchive --page 7 --page 8
& $ocr archive structure .\论文.ocrarchive --all --automatic
```

`pages[].blocks` 按阅读顺序排列。每项给出类别、像素矩形、栏号及适用的标题层级。`target` 是同页图表的 ID，`continued_from` 是上一页表格的 ID。查询关联的源表时可把上一页一起指定。`--automatic` 返回自动候选。默认读取同目录已保存的结构复核，`reviewed` 表明该页使用了人工校订。

## 检查排序建议

```powershell
& $ocr page-order .\练习.ocrproj
```

`pages` 列出工作稿中的页面 ID 和排序线索。每种证据给出的 ID 顺序在 `orders` 中，`recommended` 是优先建议。`conflicts` 列出读到多个页码、重复及线索矛盾等情况。该命令返回当前已保存的自选页序 `current_custom_order`，供调用者比较。用桌面确认和保存页序后，可用现有 `export --scope custom` 合册。

## 导出 Markdown、JSON 和原图裁片

```powershell
& $ocr bundle .\练习.ocrproj --scope custom --preset notes --output .\练习笔记
& $ocr bundle .\练习.ocrproj --scope notebook --preset notes --output .\错题本
& $ocr archive bundle .\论文.ocrarchive --all --preset research --output .\论文笔记
& $ocr archive bundle .\报告.ocrarchive --page 3 --page 4 --template .\配置.json --output .\报告摘录
& $ocr archive combine .\报告.ocrarchive --page 4 --page 3 --output .\报告合册.pdf
```

输出目录需要使用新名称。可迁移整个文件夹，Markdown、JSON 和裁片引用均可继续使用。`document.json` 的 `schema_version` 为 1，`pages[].blocks` 保持阅读顺序。`source_page` 从 1 起算。`bounds` 对应屏幕显示方向下的整页，`input_bounds` 对应初始输入方向。坐标按左上角起算。归档题注和续表可通过 `target` 与 `continued_from` 查找同一导出里的块。对跨页关联可多选一页，以把被引用的上一页一起导出。

处理接收到的交换目录时，可先校验 JSON 与 PNG 裁片。使用源码环境时，将 `ocr-cli` 换成 `python -X utf8 -m ocr_cli`。

```powershell
ocr-cli validate-ir 'D:\整理输出\论文结构\document.json'
ocr-cli validate-ir 'D:\整理输出\论文结构\document.json' --json-only
```

读取 `valid` 与 `issues`。仅有 JSON 时可传 `--json-only`。依照 `pages` 和 `blocks` 的数组顺序读取，保留未知字段，优先使用有 `latex` 的片段或 `asset.path` 指向的图表裁片。需要独立生成离线 HTML 可参照 [结构交换规范和示例](结构交换规范.md)。

## 本地版面建议

外部工具可以给当前工作稿页生成三种文字角色建议。`layout-review` 读取当前页或预检建议。真实采纳通过桌面逐条确认，使用现有工作稿校对和撤销流程。

```powershell
& $ocr layout-review '.\练习.ocrproj' --page 2
& $ocr layout-review '.\练习.ocrproj' --page 2 --suggestions '.\版面建议.json'
```

页面从 1 起算。读取第一条命令返回的 `target`。其中的 `page_id` 和 `page_token` 对应当前页、图像、方向及识别范围。每个 `lines` 条目的 `bounds` 是显示方向下的整页像素框，`line_id` 与 `inspect` 的识别行 ID 共用。保存建议文件时，把以下占位符替换为相应实际值。

```json
{
  "format": "studyocr.layout-suggestions",
  "schema_version": 1,
  "page_id": "target.page_id",
  "page_token": "target.page_token",
  "provider": "本地候选来源名称",
  "items": [
    { "line_id": "target.lines 中的实际 line_id", "role": "heading", "confidence": 0.82 }
  ]
}
```

- 角色可用 `heading`、`paragraph`、`caption`。可省略置信度，所填数值只显示给审阅人。每页最多 500 条，文件上限 1 MiB。建议来源随文件填写，用于界面标识。
- `ready` 表示可核对，`protected` 表示已有人工校对、明确排除项或已确认结构／题注关联覆盖该行，`unchanged` 表示当前角色相同，`stale` 表示对应识别行已改变。图片、方向或识别范围不匹配会拒绝整份文件。
- 桌面从 **编辑 → 本地版面建议 → 启用本地建议审阅（本次运行）** 打开入口，选中所需条目后确认。重新运行软件时恢复为关闭。此环节读取本地文件，版面模型由外部工具自行准备，正式应用使用现有离线规则。

`template.json` 使用 `version` 1，`preset` 可为 `research`、`notes` 或 `report`。可配置 `title` 字符串及 `page_headings`、`source_markers`、`include_running` 布尔值。重跑时沿用相同来源、选页与提取参数，并用 `--template` 读取保存的配置。归档默认使用已保存的结构复核，可用 `--automatic` 返回自动结构导出。

`archive bundle` 和 `archive combine` 按 `--page` 的输入顺序输出，每个原页只可选一次。可搜索合册保留页面图像和原归档的文字层。JSON 的 `continued_from_page` 即使在前一原页未选中时也给出其源页码。

- `source_id` 是工作稿页面 ID，`sheet_name` 可为错题选区名称。`bounds` 是软件当前显示方向下的整页坐标，`input_bounds` 是图片导入并应用初始显示方向后、软件旋转前的坐标。两者均为 `[left, top, right, bottom]` 像素矩形。
- `block_id` 用于关联同一页上的文字行、原生对象和生成块。文字或类别校对、保存重开、软件旋转以及切换导出预设时，原图范围相同的来源可继续关联。重新识别改变原图区间，或手动拆并改变边界时，新的块可能得到新的 ID。发送修改仍使用最近一次 `inspect` 返回的 `line_id`，已有校对协议继续有效。
- `lines` 与 `objects` 表示当前范围内外可核对的文字与原生对象，其中 `state` 区分人工确认与识别结果，原生对象用 `in_scope` 标识有无落在当前识别范围。`ocr_text` 可保留首次修改前的 OCR，人工补录或历史稿没有原始证据时允许为空。`suggestions` 是结构候选，`suppressed_ocr` 是重识别时被人工确认覆盖的候选，`inactive_confirmations` 是留在工作稿中的选区外确认。
- `export --source-map` 附加按格式排列的 `source_maps`。A4 讲义列出实际参与排版的来源和块，照片 PDF 列出输出页与进入搜索层的来源 ID。裁切含现有 `asset_id` 与基于原图范围的 `source_asset_id`。
- `export --scope custom` 使用工作稿保存的自选页序。照片 PDF 可含未识别的整页。Word 与白底 PDF 遇到自选未识别页会提示，避免先生成不完整的文件。已有 `pages` 和 `collection` 的范围含义照常。

```powershell
& $ocr inspect .\练习.ocrproj --source-map
& $ocr export .\练习.ocrproj --scope custom --layout handout --pdf-style photo --docx .\订正.docx --pdf .\照片.pdf --source-map
```

在 `export` 后加 `--asset-audit` 可得到按文档格式分列的 `asset_audit`。每个资产含 `asset_id`、旋转校正后原图的 `bounds`，拼合图还列出 `parts`。单元格截图给出所在表格的范围和从 1 开始的行列号。原生表格的 `replacements` 记录可能由该表格取代的检测区域及仍保留的单元格裁切 ID。原生表格可使用 `@crop(左,上,右,下)` 作为单元格内容，坐标以表格框的宽高归一化为 0–1000。
