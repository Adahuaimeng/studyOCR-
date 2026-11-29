# v1.2.0 回归基线

在项目根目录使用已安装 `requirements.txt` 的 Windows Python 环境运行。

```powershell
python -m tests.baseline
```

默认检查历史合成工作稿的 SHA-256，然后运行旧稿读写、Agent CLI JSON v1、拒绝覆盖、Word 原生公式和表格、长段跨页、目录页码、裁切溯源及照片 PDF 搜索层检查。默认模式使用固定工作稿和合成输入，适合每次小提交运行。

8.4 的可选压测在 Windows 上用 `psutil` 记录进程峰值工作集和试用目录采样大小。两个输出目录均需要使用新名称。

```powershell
python -m pip install psutil
python -X utf8 -m tests.batch_volume_trial '.\发布 版本八\百页试用' --scale 100
python -X utf8 -m tests.batch_volume_trial '.\发布 版本八\千页试用' --scale 1000
```

百页组执行真实 OCR 和进程强制关停，随后核查工作稿及照片 PDF。千页组用模拟 OCR 验证队列和分册，两个组的耗时与峰值分别记录。

9.1 的规则校准和新资料盲测使用 `python -X utf8 -m tests.rule_baseline`。输入冻结、指标和复跑命令见 [识别与结构评测基线](../识别与结构评测基线.md)。

9.3 用 `python -X utf8 -m unittest tests.test_layout_review -v` 核对原始识别行 ID、文件校验、人工内容优先、保存重开、结构导出及 CLI 只读。桌面需分别核对默认关闭、原图定位、取消、只应用勾选且可确认的行、撤销及关闭后正常导出。

```powershell
python -m tests.baseline --real --report "$env:TEMP\studyocr-baseline.json"
python -m tests.baseline --warm --portable ".\发布 版本三\StudyOCR-1.2.0-win-x64\ocr-cli.exe"
```

- `--real` 使用 v1.2.0 的九张实拍图。需要时可用 `git restore --source=v1.2.0 --worktree -- examples/images` 把它们恢复到本地。v2.0.0 源码快照不附带这些照片。五张反馈图验证方向、页序、识别行数和 A4 Word/PDF 导出；四张基础图按印刷、手写、混排和函数图表样本，冻结方向、行数与分类集合。本基线记录的是固定输入对照，字符和图表准确率仍需真值标注。
- `--warm` 在新进程中复用本次五张图的方向缓存，仍完整执行 OCR。 `--portable` 用独立空缓存测同批免安装版。输出分别列进程启动到工作稿落盘总耗时、方向探测耗时合计和 OCR 耗时合计。不同负载下的结果应分开记录。
- `--report` 将结果另存为新的 JSON 文件。测试用工作稿和导出文件在临时目录生成。当前目录的原始样张、模型和现有用户缓存可继续独立使用。

## 固定样本

- 三份小型合成历史工作稿分别由仓库曾发布的 1.0.0、1.1.0、1.2.0 Windows CLI 实际生成，内容是合成中文与英文样例。它们覆盖三个发行版本，工作稿的底层格式版本均为 1。
- 九份照片来自 v1.2.0 发布源码的 `examples/images`。`fixtures/baseline.json` 记录源标签、源码提交、样本哈希、预期方向和 CLI 字段。
- 长段由代码生成，包含一个跨多页的混合段和一个带公式与原图局部截图的表格，用于区分渲染和结构回归。

## Git 工作方式

从发布基线建立开发分支，按一项可验证的变更提交。先提交用例或预期，再提交功能，最后独立记录实测结果。公开分支合入前至少运行默认检查，涉及 OCR 或布局变化时再运行实拍。测试使用合成稿和已公开样图，本机发布包及反馈材料由 `.gitignore` 排除。

验证工作稿原图坐标、重识别保留、批量恢复与自选导出的新增检查可通过 `python -m unittest tests.test_document_source -v` 单独运行。

扫描 PDF 导入、单页故障、纠偏坐标、原图保真和双页切换可用 `python -m unittest tests.test_scan_import -v` 复跑。用例现场生成图像型 PDF。

用 `python -m unittest tests.test_quick_workflow -v` 检查快速推荐、自选顺序、双轨导出与空页处理。验证桌面时，导入两页扫描 PDF 后点击推荐，等待照片预览并保存。随后用「其他结果」预览 A4 Word 并保存，核对两份输出的页序及 Word 结构。另点「原图复核」检查是否能定位。首次保存对话框和人工复核单列。

第四阶段发布验收使用十个独立批次。

```powershell
python -m tests.acceptance_45 ".\发布 版本四\新验收目录" --samples ".\测试图片"
```

输出目录需要尚未存在。省略 `--samples` 时，低光批次用程序生成的照片。印刷件评分逐份检查导航标题、正文词句与顺序、应保留的表格和阻断性排版问题，合格线为 85%。示例 Word 在评分结束后可加入人工确认表格，验收 JSON 会注明。已有照片样例、原文件和源工作稿由本地命令读取。

5.1 题目分区测试与验收命令如下。

```powershell
python -m unittest tests.test_question_regions -v
python -X utf8 -m tests.question_boundary_acceptance --font C:/Windows/Fonts/msyh.ttc
```

验收脚本现场生成 12 页、60 道有坐标标注的题，跑本地 OCR 后按页匹配起始边界。纵向偏差上限 20 像素，横向 55 像素，每个标注只匹配一次。额外候选计为误报，漏题计为漏报。必保图必须归属正确题目并覆盖标注面积的至少 80%。报告逐页列出漏题、额外候选和图表检查，生成样卷的结果与实拍抽查分开记录。

用 `python -m unittest tests.test_study_notebook -v` 复核三种整理方式、手写转写顺序、标签、旋转和重排后重开，以及 Agent 可选字段。桌面可用一条跨页错题、一条框选笔记和一条旧导出选区分别验证三种方式，重排后保存并重开，逐一返回原图或对比裁片。

用 `python -m unittest tests.test_worksheet -v` 核对学生版和教师版的 Word、PDF、题序与图表。用例检查正文、PDF 搜索文字、内嵌图片、附带数据，以及答案区域与文字同一行、压到图表或位于旋转拆分页时的提示。桌面在预览中逐题核对后成对导出，另用一题故意让图表跨到答案区，验证可回原图以及教师版仍可单独导出。

用 `python -m unittest tests.test_formula_export -v` 检查已确认公式的 OMML、LaTeX、自选页序及坐标。公式识别的本地试验及独立候选环境见 [本地公式试验报告](../本地公式试验报告.md)。

用 `python -m unittest tests.test_document_archive -v` 检查原件字节恢复、归档页序、签章颜色、混合文字层与原页搜索坐标。损坏成员应在写出目标之前失败。桌面打开实际归档，搜索短语，双击后应显示匹配页并框出原文行。实拍验收按源文件、页尺寸、嵌入图像和归档 PDF 搜索词逐项比对。
## 有框表格专项验收

可用可选的本地开发依赖 PyMuPDF 和 apted，执行 `python -m tests.archive_table_benchmark "测试图片" --output 验收结果.json`。脚本以样本目录的 `_tables.json` 定位有矢量线及有效文字层的合同和工程表，通过独立 PDF 矢量线与字符位置生成对照。结构分数采用结构型 TEDS，未找到的表得零分。单元格文字按归一化完整值及证据范围比较。扫描样本的金额和结构需另行对照原页。

## 多栏与图表关联专项验收

用 Agent CLI 将三号样本建档为 `21.ocrarchive` 和 `22.ocrarchive`。在安装可选开发依赖 PyMuPDF 的环境执行 `python -m tests.archive_structure_benchmark "测试图片/三号训练样本" "发布 版本七/结构试用" --output 验收结果.json`。顺序测试从人工核过的页面区段抽取原页坐标，单独统计栏内和跨栏对。图注与表题用预标的原图或表内坐标检查绑定。

## 页序与分册验收

执行 `python -m tests.page_order_benchmark "测试图片" --output 验收结果.json`，以工作区现有文档渲染 10 批排序样本。页脚用本地 OCR 读取，拍摄时间用写入 EXIF 的模拟值。该脚本逐批检查完整建议页序、去除指定页、手动换序及切分结果。可用 `--project` 另存首批试用工作稿。

## Markdown 和 JSON 导出验收

用 `python -m unittest tests.test_structured_export -v` 核对自选页序、已确认公式、Markdown 表与单元格裁片，并验证整目录移动、模板重跑、脚注、原图关联和错题本模式。实际长文档可用 Agent 的 `archive bundle` 重跑，与 PDF 原页像素和输出文件逐一对照。
