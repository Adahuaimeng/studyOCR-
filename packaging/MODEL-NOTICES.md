# StudyOCR 便携版 OCR 模型来源

本包通过 RapidOCR 3.10.0 的配置取得 PaddleOCR 预训练权重的 ONNX 转换版。上游模型权利归 Baidu／PaddleOCR 相应权利方，Apache-2.0 许可全文随 RapidOCR 依赖许可附带。RapidOCR 的 MODEL_LICENSES.md 另外提供了旧版方向分类模型的归属与来源。

| ONNX 文件 | 上游模型 | SHA-256 |
| --- | --- | --- |
| ch_PP-OCRv5_det_mobile.onnx | [PP-OCRv5_mobile_det](https://huggingface.co/PaddlePaddle/PP-OCRv5_mobile_det) | 4d97c44a20d30a81aad087d6a396b08f786c4635742afc391f6621f5c6ae78ae |
| ch_PP-OCRv5_rec_mobile.onnx | [PP-OCRv5_mobile_rec](https://huggingface.co/PaddlePaddle/PP-OCRv5_mobile_rec) | 5825fc7ebf84ae7a412be049820b4d86d77620f204a041697b0494669b1742c5 |
| ch_PP-OCRv5_rec_server.onnx | [PP-OCRv5_server_rec](https://huggingface.co/PaddlePaddle/PP-OCRv5_server_rec) | e09385400eaaaef34ceff54aeb7c4f0f1fe014c27fa8b9905d4709b65746562a |
| ch_ppocr_mobile_v2.0_cls_mobile.onnx | [PaddleOCR 文字方向分类](https://github.com/PaddlePaddle/PaddleOCR/blob/main/docs/version2.x/ppocr/model_list.en.md) | e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c |

前三个散列与 RapidOCR 3.10.0 的 default_models.yaml 一致。方向分类散列与 RapidOCR 的模型归属说明一致。StudyOCR 使用上游转换后的权重。 [PaddleOCR 许可证](https://github.com/PaddlePaddle/PaddleOCR/blob/main/LICENSE)
