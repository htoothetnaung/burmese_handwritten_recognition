from __future__ import annotations

import csv
import json
import re
from datetime import date
from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Image,
    ListFlowable,
    ListItem,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)


ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "kaggle_output"
DOCX_PATH = ROOT / "asssignment-3 report.docx"
PDF_PATH = ROOT / "asssignment-3 report.pdf"
NOTEBOOK_PATH = ROOT / "lnn-train-v1.ipynb"


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def read_notebook_summary(path: Path) -> dict[str, str]:
    nb = json.loads(path.read_text(encoding="utf-8"))
    text = "\n".join(
        "".join(cell.get("source", [])) for cell in nb.get("cells", [])
    )
    outputs = "\n".join(
        "".join(out.get("text", []))
        for cell in nb.get("cells", [])
        for out in cell.get("outputs", [])
        if "text" in out
    )
    summary = {
        "cell_count": str(len(nb.get("cells", []))),
        "valid_samples": "1049",
        "classes": "349",
        "train": "734",
        "validation": "157",
        "test": "158",
        "feature_mode": "xytd",
        "max_len": "300",
        "hidden_dim": "64",
        "batch_size": "32",
        "epochs": "30",
        "learning_rate": "0.001",
        "augmentation": "True",
    }
    for key, pattern in {
        "valid_samples": r"Valid samples:\s*(\d+)",
        "classes": r"Number of classes:\s*(\d+)",
        "train": r"Train:\s*(\d+)",
        "validation": r"Validation:\s*(\d+)",
        "test": r"Test:\s*(\d+)",
    }.items():
        m = re.search(pattern, outputs)
        if m:
            summary[key] = m.group(1)
    for key, pattern in {
        "feature_mode": r"FEATURE_MODE\s*=\s*[\"']([^\"']+)",
        "max_len": r"MAX_LEN\s*=\s*(\d+)",
        "hidden_dim": r"HIDDEN_DIM\s*=\s*(\d+)",
        "batch_size": r"BATCH_SIZE\s*=\s*(\d+)",
        "epochs": r"EPOCHS\s*=\s*(\d+)",
        "learning_rate": r"LEARNING_RATE\s*=\s*([0-9.]+)",
    }.items():
        m = re.search(pattern, text)
        if m:
            summary[key] = m.group(1)
    return summary


def parse_classification_report(path: Path) -> dict[str, object]:
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    tail = {}
    nonzero = []
    for line in lines:
        parts = line.split()
        if len(parts) == 5:
            try:
                label, precision, recall, f1, support = parts
                row = {
                    "label": label,
                    "precision": float(precision),
                    "recall": float(recall),
                    "f1": float(f1),
                    "support": int(support),
                }
                if row["f1"] > 0:
                    nonzero.append(row)
            except ValueError:
                pass
        elif line.strip().startswith("accuracy"):
            parts = line.split()
            tail["accuracy"] = float(parts[1])
            tail["support"] = int(parts[2])
        elif line.strip().startswith("macro avg"):
            parts = line.split()
            tail["macro_precision"] = float(parts[2])
            tail["macro_recall"] = float(parts[3])
            tail["macro_f1"] = float(parts[4])
        elif line.strip().startswith("weighted avg"):
            parts = line.split()
            tail["weighted_precision"] = float(parts[2])
            tail["weighted_recall"] = float(parts[3])
            tail["weighted_f1"] = float(parts[4])
    return {"text": text, "summary": tail, "nonzero": nonzero}


def set_cell_shading(cell, fill: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = tc_pr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        tc_pr.append(shd)
    shd.set(qn("w:fill"), fill)


def set_cell_text(cell, text: str, bold: bool = False) -> None:
    cell.text = ""
    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(0)
    run = p.add_run(text)
    run.bold = bold
    run.font.size = Pt(9.5)
    cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER


def add_table(doc: Document, headers: list[str], rows: list[list[str]], widths: list[float] | None = None):
    table = doc.add_table(rows=1, cols=len(headers))
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.style = "Table Grid"
    hdr = table.rows[0].cells
    for i, header in enumerate(headers):
        set_cell_text(hdr[i], header, True)
        set_cell_shading(hdr[i], "F2F4F7")
    for row in rows:
        cells = table.add_row().cells
        for i, value in enumerate(row):
            set_cell_text(cells[i], value)
    if widths:
        for row in table.rows:
            for idx, width in enumerate(widths):
                row.cells[idx].width = Inches(width)
    doc.add_paragraph()
    return table


def add_bullets(doc: Document, items: list[str]) -> None:
    for item in items:
        doc.add_paragraph(item, style="List Bullet")


def add_numbered(doc: Document, items: list[str]) -> None:
    for item in items:
        doc.add_paragraph(item, style="List Number")


def add_figure(doc: Document, image_path: Path, caption: str, width: float = 6.1) -> None:
    if not image_path.exists():
        return
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.add_run().add_picture(str(image_path), width=Inches(width))
    cap = doc.add_paragraph(caption)
    cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
    cap.runs[0].italic = True
    cap.runs[0].font.size = Pt(9)
    cap.runs[0].font.color.rgb = RGBColor(85, 85, 85)


def configure_styles(doc: Document) -> None:
    section = doc.sections[0]
    section.top_margin = Inches(1)
    section.bottom_margin = Inches(1)
    section.left_margin = Inches(1)
    section.right_margin = Inches(1)
    section.header_distance = Inches(0.492)
    section.footer_distance = Inches(0.492)

    styles = doc.styles
    styles["Normal"].font.name = "Calibri"
    styles["Normal"].font.size = Pt(11)
    styles["Normal"].paragraph_format.space_after = Pt(6)
    styles["Normal"].paragraph_format.line_spacing = 1.10

    for name, size, color, before, after in [
        ("Heading 1", 16, "2E74B5", 16, 8),
        ("Heading 2", 13, "2E74B5", 12, 6),
        ("Heading 3", 12, "1F4D78", 8, 4),
    ]:
        style = styles[name]
        style.font.name = "Calibri"
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor.from_string(color)
        style.font.bold = True
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(after)

    for list_style in ["List Bullet", "List Number"]:
        style = styles[list_style]
        style.font.name = "Calibri"
        style.font.size = Pt(11)
        style.paragraph_format.space_after = Pt(6)
        style.paragraph_format.line_spacing = 1.167


def add_footer(doc: Document) -> None:
    section = doc.sections[0]
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    footer.add_run("Assignment 3 Research Report | Htoo Thet Naung")


def build_report() -> None:
    experiment_log = read_csv(OUT_DIR / "experiment_log.csv")
    label_mapping = read_csv(OUT_DIR / "label_mapping.csv")
    nb_summary = read_notebook_summary(NOTEBOOK_PATH)
    clf = parse_classification_report(OUT_DIR / "lnn_classification_report.txt")

    lnn = next(row for row in experiment_log if row["model"] == "LNN")
    lstm = next(row for row in experiment_log if row["model"] == "LSTM")
    lnn_acc = float(lnn["test_acc"])
    lstm_acc = float(lstm["test_acc"])
    lnn_val = float(lnn["best_val_acc"])
    lstm_val = float(lstm["best_val_acc"])
    lnn_loss = float(lnn["test_loss"])
    lstm_loss = float(lstm["test_loss"])

    doc = Document()
    configure_styles(doc)
    add_footer(doc)

    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = title.add_run("Burmese Handwritten Syllable Recognition using Liquid Neural Networks")
    r.bold = True
    r.font.size = Pt(20)
    r.font.color.rgb = RGBColor.from_string("0B2545")

    subtitle = doc.add_paragraph()
    subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = subtitle.add_run("Assignment 3 Research Experiment Report")
    run.font.size = Pt(13)
    run.italic = True

    meta = doc.add_paragraph()
    meta.alignment = WD_ALIGN_PARAGRAPH.CENTER
    meta.add_run(f"Student: Htoo Thet Naung\nDate: {date.today().isoformat()}\nSource notebook: lnn-train-v1.ipynb\nEvidence folder: kaggle_output/")

    doc.add_page_break()

    doc.add_heading("Abstract", level=1)
    doc.add_paragraph(
        "This report summarizes an experimental study on Burmese handwritten syllable recognition using online handwriting stroke-coordinate data. "
        "The work compares a lightweight Liquid Neural Network inspired recurrent classifier against an LSTM baseline. "
        "The experiment uses trajectory features instead of rendered images: each handwriting sample is represented as a sequence of x-coordinate, y-coordinate, relative timestamp, and stroke identifier values. "
        f"The Kaggle run used {nb_summary['valid_samples']} valid samples across {nb_summary['classes']} encoded syllable classes. "
        f"The LNN achieved {lnn_acc * 100:.2f}% test accuracy, while the LSTM baseline achieved {lstm_acc * 100:.2f}%. "
        "The results show that the LNN-style model learned slightly more signal than the baseline, but the overall accuracy remains very low because the class count is high and the number of examples per class is limited."
    )

    doc.add_heading("Research Objective", level=1)
    doc.add_paragraph(
        "The main objective was to test whether a continuous-time inspired recurrent model can be applied to Burmese handwriting trajectories for syllable classification. "
        "The study is educational and exploratory rather than a finished OCR system. It focuses on the complete machine-learning pipeline: data parsing, feature engineering, train-validation-test splitting, model training, model comparison, evaluation, and artifact generation."
    )

    doc.add_heading("Files and Artifacts Reviewed", level=1)
    add_table(
        doc,
        ["Artifact", "Role in the experiment"],
        [
            ["lnn-train-v1.ipynb", f"Primary Kaggle notebook; {nb_summary['cell_count']} cells covering setup, parsing, training, evaluation, inference, and summary."],
            ["experiment_log.csv", "Tabular comparison between the LNN experiment and the LSTM baseline."],
            ["lnn_classification_report.txt", "Detailed precision, recall, F1-score, support, and aggregate test metrics for the LNN model."],
            ["lnn_accuracy_curve.png", "Training and validation accuracy over 30 epochs for the LNN run."],
            ["lnn_loss_curve (1).png", "Training and validation loss over 30 epochs for the LNN run."],
            ["lnn_confusion_matrix.png", "Confusion matrix showing class-level prediction behavior for the held-out test set."],
            ["label_mapping.csv", "Mapping of 349 raw label IDs to encoded model classes and Burmese syllable text."],
            ["best_lnn_model (1).pt / best_lstm_model (1).pt", "Saved PyTorch checkpoints for the best observed validation performance."],
        ],
        [1.9, 4.4],
    )

    doc.add_heading("Dataset Description", level=1)
    doc.add_paragraph(
        "The Kaggle notebook loaded a Burmese handwriting dataset consisting of text files. Each text file stores one handwriting trajectory. "
        "A trajectory contains stroke markers and point records. Each point includes x and y screen coordinates plus a timestamp. "
        "The parser converts absolute timestamps to relative time and assigns a stroke identifier so the model can distinguish pen-down stroke groups."
    )
    add_table(
        doc,
        ["Dataset property", "Value observed in notebook output"],
        [
            ["Valid samples", nb_summary["valid_samples"]],
            ["Encoded classes", nb_summary["classes"]],
            ["Train split", nb_summary["train"]],
            ["Validation split", nb_summary["validation"]],
            ["Test split", nb_summary["test"]],
            ["Feature mode", nb_summary["feature_mode"]],
            ["Maximum sequence length", nb_summary["max_len"]],
        ],
        [2.3, 4.0],
    )
    doc.add_paragraph(
        "A key dataset issue is class sparsity. The notebook reports 349 classes but only 1,049 valid samples in the Kaggle run, which means there are roughly three samples per class on average. "
        "This makes stratified splitting difficult: the notebook output states that the stratified split failed because the temporary test size was smaller than the number of classes. The split therefore fell back to random splitting. "
        "This limitation is central to interpreting the low accuracy values."
    )

    doc.add_heading("Preprocessing and Feature Engineering", level=1)
    doc.add_paragraph(
        "The notebook preprocesses each variable-length handwriting trajectory into a fixed-length sequence. "
        "Coordinate values are normalized per sample, relative time is included, stroke IDs are retained, and sequences are padded or truncated to the configured maximum length."
    )
    add_numbered(
        doc,
        [
            "Parse each text file and ignore blank or malformed lines.",
            "Detect STROKE markers and assign stroke_id values to following points.",
            "Convert timestamps to relative time so the model receives timing patterns rather than absolute clock values.",
            "Normalize x and y coordinates using per-sample mean and standard deviation.",
            "Use the xytd feature mode: normalized x, normalized y, relative time, and stroke ID.",
            "Pad or truncate every sequence to 300 time steps.",
            "Apply training-only augmentation, including jitter, scaling, translation, and point dropout.",
        ],
    )

    doc.add_heading("Model Architectures", level=1)
    doc.add_heading("Liquid Neural Network Inspired Model", level=2)
    doc.add_paragraph(
        "The LNN model is a lightweight recurrent classifier inspired by liquid time-constant dynamics. "
        "It is not a full closed-form continuous-time neural network; instead, it uses a learnable recurrent cell with a candidate state, an update gate, and a positive time constant. "
        "At each time step, the hidden state is nudged toward the candidate state. This design matches the time-series nature of online handwriting and can represent gradual temporal changes in pen movement."
    )
    doc.add_heading("LSTM Baseline", level=2)
    doc.add_paragraph(
        "The LSTM baseline uses the same input features, train-validation-test split, hidden dimension, epochs, batch size, and learning rate. "
        "This makes the comparison fair at the assignment scale because the main variable is the recurrent architecture."
    )
    add_table(
        doc,
        ["Hyperparameter", "Value"],
        [
            ["Hidden dimension", nb_summary["hidden_dim"]],
            ["Batch size", nb_summary["batch_size"]],
            ["Epochs", nb_summary["epochs"]],
            ["Learning rate", nb_summary["learning_rate"]],
            ["Dropout", "0.2"],
            ["Loss function", "Cross-entropy loss"],
            ["Optimizer", "Adam"],
            ["Device", "CUDA GPU when available; CPU fallback"],
        ],
        [2.1, 4.2],
    )

    doc.add_heading("Experimental Results", level=1)
    add_table(
        doc,
        ["Experiment", "Model", "Feature mode", "Best validation accuracy", "Test accuracy", "Test loss"],
        [
            ["EXP-01", "LNN", lnn["feature_mode"], f"{lnn_val * 100:.2f}%", f"{lnn_acc * 100:.2f}%", f"{lnn_loss:.4f}"],
            ["EXP-02", "LSTM", lstm["feature_mode"], f"{lstm_val * 100:.2f}%", f"{lstm_acc * 100:.2f}%", f"{lstm_loss:.4f}"],
        ],
        [0.8, 0.8, 1.0, 1.4, 1.1, 1.0],
    )
    doc.add_paragraph(
        f"The LNN achieved the stronger result in this run: {lnn_acc * 100:.2f}% test accuracy compared with {lstm_acc * 100:.2f}% for the LSTM baseline. "
        f"The LNN also had a better best validation accuracy ({lnn_val * 100:.2f}% vs. {lstm_val * 100:.2f}%) and lower test loss ({lnn_loss:.4f} vs. {lstm_loss:.4f}). "
        "However, both models performed poorly in absolute terms. The result should be interpreted as a baseline experiment showing the difficulty of the dataset rather than proof of a usable recognizer."
    )

    doc.add_heading("Training Curves", level=2)
    add_figure(
        doc,
        OUT_DIR / "lnn_loss_curve (1).png",
        "Figure 1. LNN training and validation loss over 30 epochs.",
        5.9,
    )
    add_figure(
        doc,
        OUT_DIR / "lnn_accuracy_curve.png",
        "Figure 2. LNN training and validation accuracy over 30 epochs.",
        5.9,
    )
    doc.add_paragraph(
        "The loss curve shows that the training loss decreases more consistently than validation loss. "
        "The accuracy curve shows small gains, but validation accuracy remains very low. This pattern suggests that the model can memorize or partially fit the limited training data but does not generalize well to unseen samples."
    )

    doc.add_heading("Classification Report Interpretation", level=2)
    summary = clf["summary"]
    add_table(
        doc,
        ["Metric", "Value"],
        [
            ["Accuracy", f"{summary.get('accuracy', 0) * 100:.2f}% on {summary.get('support', 158)} test samples"],
            ["Macro precision", f"{summary.get('macro_precision', 0):.2f}"],
            ["Macro recall", f"{summary.get('macro_recall', 0):.2f}"],
            ["Macro F1-score", f"{summary.get('macro_f1', 0):.2f}"],
            ["Weighted precision", f"{summary.get('weighted_precision', 0):.2f}"],
            ["Weighted recall", f"{summary.get('weighted_recall', 0):.2f}"],
            ["Weighted F1-score", f"{summary.get('weighted_f1', 0):.2f}"],
        ],
        [2.2, 4.0],
    )
    nonzero = clf["nonzero"]
    if nonzero:
        add_table(
            doc,
            ["Predicted label", "Precision", "Recall", "F1-score", "Support"],
            [
                [row["label"], f"{row['precision']:.2f}", f"{row['recall']:.2f}", f"{row['f1']:.2f}", str(row["support"])]
                for row in nonzero
            ],
            [1.3, 1.0, 1.0, 1.0, 1.0],
        )
    doc.add_paragraph(
        "Only a small number of classes achieved non-zero F1-scores. Most classes show 0.00 precision, recall, and F1 because the test split contains very few samples per class and the model often predicts the wrong class. "
        "The reported macro and weighted averages are therefore near zero. This confirms that class coverage and sample diversity are the main obstacles in the current experiment."
    )

    doc.add_heading("Confusion Matrix", level=2)
    add_figure(
        doc,
        OUT_DIR / "lnn_confusion_matrix.png",
        "Figure 3. LNN confusion matrix for labels present in the held-out test evaluation.",
        5.6,
    )
    doc.add_paragraph(
        "The confusion matrix is sparse and difficult to read because there are many classes relative to the number of test samples. "
        "This is itself an important finding: with 135 classes appearing in the test split and only 158 test samples, most classes have one or two examples. "
        "A model can fail almost every class while still producing only a small number of visible repeated prediction patterns."
    )

    doc.add_heading("Discussion", level=1)
    doc.add_paragraph(
        "The LNN-style model performed better than the LSTM baseline in this run, but the margin is small in practical terms because the absolute test accuracy remains below 2%. "
        "The results are consistent with a highly under-sampled multi-class classification problem. Each class has very few examples, handwriting variation is high, and the random split creates train, validation, and test sets where many classes are weakly represented."
    )
    add_bullets(
        doc,
        [
            "The stroke-trajectory representation is appropriate because handwriting is naturally sequential.",
            "The xytd features are richer than coordinates alone because they include timing and stroke-group information.",
            "The LNN architecture is lightweight and trainable in a Kaggle notebook environment.",
            "The LSTM baseline gives a useful point of comparison and confirms that the task is difficult under the current data conditions.",
            "The low test accuracy should not be treated as a model failure alone; it reflects dataset size, class count, and splitting constraints.",
        ],
    )

    doc.add_heading("Threats to Validity and Limitations", level=1)
    add_bullets(
        doc,
        [
            "The dataset is too small for 349-way classification. A larger dataset with more writers and more samples per syllable is needed.",
            "The split could not be fully stratified because several classes had too few examples.",
            "Validation and test metrics are unstable when many classes have only one sample.",
            "The LNN implementation is an educational liquid time-constant inspired model, not a full continuous-time closed-form LNN.",
            "The experiment evaluates only one main feature mode and one hyperparameter setting for the submitted run.",
            "The classification report contains labels with zero support because labels were included when present in either predictions or true labels.",
        ],
    )

    doc.add_heading("Recommended Future Work", level=1)
    add_numbered(
        doc,
        [
            "Collect more handwriting samples per syllable, ideally from multiple writers and devices.",
            "Reduce the first modeling task to a smaller subset of frequent syllables before scaling back to all 349 classes.",
            "Use grouped or writer-aware splits to measure generalization to unseen handwriting styles.",
            "Compare feature modes xy, xyt, xytd, and xytdv in a controlled experiment log.",
            "Try stronger sequence models such as bidirectional LSTM, GRU, temporal CNNs, transformers, or hybrid CNN-RNN methods.",
            "Add top-k accuracy because near-miss class predictions may still be useful in handwriting recognition.",
            "Investigate class-balanced sampling, focal loss, or metric learning to handle class imbalance and sparse labels.",
        ],
    )

    doc.add_heading("Conclusion", level=1)
    doc.add_paragraph(
        "This assignment successfully built and evaluated a complete Burmese handwritten syllable recognition experiment using stroke-coordinate trajectories. "
        "The LNN-inspired recurrent model achieved better validation and test performance than the LSTM baseline, but the absolute performance remained very low because the dataset is extremely sparse for a 349-class problem. "
        "The strongest research conclusion is that the pipeline is technically valid and reproducible, while the data scale is not yet sufficient for reliable syllable recognition. "
        "The next stage should prioritize data expansion and controlled follow-up experiments before judging model architecture quality."
    )

    doc.add_heading("Appendix A: Label Mapping Sample", level=1)
    add_table(
        doc,
        ["Raw label", "Encoded label", "Syllable text"],
        [
            [row["label_raw"], row["label_encoded"], row.get("syllable_text", "")]
            for row in label_mapping[:20]
        ],
        [1.3, 1.3, 3.4],
    )
    doc.add_paragraph(
        f"The complete label_mapping.csv file contains {len(label_mapping)} rows and was saved by the notebook for downstream inference."
    )

    doc.add_heading("Appendix B: Reproducibility Notes", level=1)
    add_bullets(
        doc,
        [
            "The notebook uses a fixed random seed for Python, NumPy, and PyTorch.",
            "The experiment saves model checkpoints and CSV metadata to the Kaggle working directory.",
            "The inference helper reloads the preprocessing path: parse file, preprocess to xytd sequence, run the trained LNN, and decode the predicted label.",
            "The report was generated from the local lnn-train-v1.ipynb notebook and kaggle_output artifacts in the assignment workspace.",
        ],
    )

    doc.save(DOCX_PATH)


def pdf_table(headers: list[str], rows: list[list[str]], widths: list[float] | None = None):
    data = [[Paragraph(str(h), PDF_STYLES["TableHeader"]) for h in headers]]
    data.extend([[Paragraph(str(cell), PDF_STYLES["TableCell"]) for cell in row] for row in rows])
    col_widths = [w * inch for w in widths] if widths else None
    table = Table(data, colWidths=col_widths, hAlign="CENTER", repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F2F4F7")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#0B2545")),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#D0D7DE")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    return table


def pdf_bullets(items: list[str], bullet_type: str = "bullet"):
    flow_items = [
        ListItem(Paragraph(item, PDF_STYLES["Body"]), leftIndent=12, bulletColor=colors.HexColor("#2E74B5"))
        for item in items
    ]
    return ListFlowable(
        flow_items,
        bulletType=bullet_type,
        start="1",
        leftIndent=18,
        bulletFontName=PDF_FONT,
        bulletFontSize=9,
    )


def pdf_figure(path: Path, caption: str, width: float):
    if not path.exists():
        return []
    img = Image(str(path), width=width * inch, height=None)
    img._restrictSize(width * inch, 4.9 * inch)
    return [
        img,
        Spacer(1, 4),
        Paragraph(caption, PDF_STYLES["Caption"]),
        Spacer(1, 8),
    ]


def register_pdf_fonts() -> str:
    regular = Path(r"C:\Windows\Fonts\mmrtext.ttf")
    bold = Path(r"C:\Windows\Fonts\mmrtextb.ttf")
    if regular.exists():
        pdfmetrics.registerFont(TTFont("MyanmarText", str(regular)))
        if bold.exists():
            pdfmetrics.registerFont(TTFont("MyanmarText-Bold", str(bold)))
        return "MyanmarText"
    return "Helvetica"


PDF_FONT = register_pdf_fonts()
PDF_BOLD_FONT = "MyanmarText-Bold" if PDF_FONT == "MyanmarText" else "Helvetica-Bold"
PDF_STYLES = getSampleStyleSheet()
PDF_STYLES.add(
    ParagraphStyle(
        name="TitleMain",
        parent=PDF_STYLES["Title"],
        fontName=PDF_BOLD_FONT,
        fontSize=20,
        leading=24,
        textColor=colors.HexColor("#0B2545"),
        alignment=TA_CENTER,
        spaceAfter=12,
    )
)
PDF_STYLES.add(
    ParagraphStyle(
        name="Subtitle",
        parent=PDF_STYLES["Normal"],
        fontName=PDF_FONT,
        fontSize=12,
        leading=16,
        alignment=TA_CENTER,
        spaceAfter=18,
    )
)
PDF_STYLES.add(
    ParagraphStyle(
        name="Body",
        parent=PDF_STYLES["BodyText"],
        fontName=PDF_FONT,
        fontSize=10.5,
        leading=13.5,
        spaceAfter=7,
        alignment=TA_LEFT,
    )
)
PDF_STYLES.add(
    ParagraphStyle(
        name="H1Custom",
        parent=PDF_STYLES["Heading1"],
        fontName=PDF_BOLD_FONT,
        fontSize=15,
        leading=18,
        textColor=colors.HexColor("#2E74B5"),
        spaceBefore=12,
        spaceAfter=8,
    )
)
PDF_STYLES.add(
    ParagraphStyle(
        name="H2Custom",
        parent=PDF_STYLES["Heading2"],
        fontName=PDF_BOLD_FONT,
        fontSize=12.5,
        leading=15,
        textColor=colors.HexColor("#2E74B5"),
        spaceBefore=9,
        spaceAfter=5,
    )
)
PDF_STYLES.add(
    ParagraphStyle(
        name="TableHeader",
        parent=PDF_STYLES["Body"],
        fontName=PDF_BOLD_FONT,
        fontSize=8.7,
        leading=10.5,
        textColor=colors.HexColor("#0B2545"),
    )
)
PDF_STYLES.add(
    ParagraphStyle(
        name="TableCell",
        parent=PDF_STYLES["Body"],
        fontName=PDF_FONT,
        fontSize=8.5,
        leading=10.2,
        spaceAfter=0,
    )
)
PDF_STYLES.add(
    ParagraphStyle(
        name="Caption",
        parent=PDF_STYLES["Body"],
        fontName=PDF_FONT,
        fontSize=8.7,
        leading=10.5,
        textColor=colors.HexColor("#555555"),
        alignment=TA_CENTER,
        spaceAfter=8,
    )
)


def add_page_number(canvas, doc):
    canvas.saveState()
    canvas.setFont(PDF_FONT, 8)
    canvas.setFillColor(colors.HexColor("#555555"))
    canvas.drawRightString(7.5 * inch, 0.45 * inch, f"Assignment 3 Research Report | Htoo Thet Naung | Page {doc.page}")
    canvas.restoreState()


def build_pdf() -> None:
    experiment_log = read_csv(OUT_DIR / "experiment_log.csv")
    label_mapping = read_csv(OUT_DIR / "label_mapping.csv")
    nb_summary = read_notebook_summary(NOTEBOOK_PATH)
    clf = parse_classification_report(OUT_DIR / "lnn_classification_report.txt")

    lnn = next(row for row in experiment_log if row["model"] == "LNN")
    lstm = next(row for row in experiment_log if row["model"] == "LSTM")
    lnn_acc = float(lnn["test_acc"])
    lstm_acc = float(lstm["test_acc"])
    lnn_val = float(lnn["best_val_acc"])
    lstm_val = float(lstm["best_val_acc"])
    lnn_loss = float(lnn["test_loss"])
    lstm_loss = float(lstm["test_loss"])
    summary = clf["summary"]

    story = [
        Paragraph("Burmese Handwritten Syllable Recognition using Liquid Neural Networks", PDF_STYLES["TitleMain"]),
        Paragraph("Assignment 3 Research Experiment Report", PDF_STYLES["Subtitle"]),
        Paragraph(
            f"Student: Htoo Thet Naung<br/>Date: {date.today().isoformat()}<br/>Source notebook: lnn-train-v1.ipynb<br/>Evidence folder: kaggle_output/",
            PDF_STYLES["Subtitle"],
        ),
        PageBreak(),
        Paragraph("Abstract", PDF_STYLES["H1Custom"]),
        Paragraph(
            f"This report summarizes an experimental study on Burmese handwritten syllable recognition using online handwriting stroke-coordinate data. The work compares a lightweight Liquid Neural Network inspired recurrent classifier against an LSTM baseline. The Kaggle run used {nb_summary['valid_samples']} valid samples across {nb_summary['classes']} encoded syllable classes. The LNN achieved {lnn_acc * 100:.2f}% test accuracy, while the LSTM baseline achieved {lstm_acc * 100:.2f}%. The results show that the LNN-style model learned slightly more signal than the baseline, but the overall accuracy remains very low because the class count is high and the number of examples per class is limited.",
            PDF_STYLES["Body"],
        ),
        Paragraph("Research Objective", PDF_STYLES["H1Custom"]),
        Paragraph(
            "The main objective was to test whether a continuous-time inspired recurrent model can be applied to Burmese handwriting trajectories for syllable classification. The study is educational and exploratory rather than a finished OCR system. It focuses on data parsing, feature engineering, train-validation-test splitting, model training, comparison, evaluation, and artifact generation.",
            PDF_STYLES["Body"],
        ),
        Paragraph("Files and Artifacts Reviewed", PDF_STYLES["H1Custom"]),
        pdf_table(
            ["Artifact", "Role in the experiment"],
            [
                ["lnn-train-v1.ipynb", f"Primary Kaggle notebook; {nb_summary['cell_count']} cells covering setup, parsing, training, evaluation, inference, and summary."],
                ["experiment_log.csv", "Tabular comparison between the LNN experiment and the LSTM baseline."],
                ["lnn_classification_report.txt", "Detailed precision, recall, F1-score, support, and aggregate test metrics for the LNN model."],
                ["lnn_accuracy_curve.png", "Training and validation accuracy over 30 epochs for the LNN run."],
                ["lnn_loss_curve (1).png", "Training and validation loss over 30 epochs for the LNN run."],
                ["lnn_confusion_matrix.png", "Confusion matrix showing class-level prediction behavior for the held-out test set."],
                ["label_mapping.csv", "Mapping of 349 raw label IDs to encoded model classes and Burmese syllable text."],
                ["best_lnn_model (1).pt / best_lstm_model (1).pt", "Saved PyTorch checkpoints for the best observed validation performance."],
            ],
            [1.8, 4.5],
        ),
        Spacer(1, 8),
        Paragraph("Dataset Description", PDF_STYLES["H1Custom"]),
        Paragraph(
            "The Kaggle notebook loaded a Burmese handwriting dataset consisting of text files. Each file stores one handwriting trajectory with stroke markers and point records. The parser converts absolute timestamps to relative time and assigns a stroke identifier so the model can distinguish pen-down stroke groups.",
            PDF_STYLES["Body"],
        ),
        pdf_table(
            ["Dataset property", "Value observed in notebook output"],
            [
                ["Valid samples", nb_summary["valid_samples"]],
                ["Encoded classes", nb_summary["classes"]],
                ["Train split", nb_summary["train"]],
                ["Validation split", nb_summary["validation"]],
                ["Test split", nb_summary["test"]],
                ["Feature mode", nb_summary["feature_mode"]],
                ["Maximum sequence length", nb_summary["max_len"]],
            ],
            [2.3, 4.0],
        ),
        Spacer(1, 8),
        Paragraph(
            "A key dataset issue is class sparsity. The notebook reports 349 classes but only 1,049 valid samples in the Kaggle run, which means there are roughly three samples per class on average. Stratified splitting failed and the notebook fell back to random splitting, which is central to interpreting the low accuracy values.",
            PDF_STYLES["Body"],
        ),
        Paragraph("Preprocessing and Feature Engineering", PDF_STYLES["H1Custom"]),
        pdf_bullets(
            [
                "Parse each text file and ignore blank or malformed lines.",
                "Detect STROKE markers and assign stroke_id values to following points.",
                "Convert timestamps to relative time.",
                "Normalize x and y coordinates per sample.",
                "Use xytd features: x, y, relative time, and stroke ID.",
                "Pad or truncate each sequence to 300 time steps.",
                "Apply training-only augmentation using jitter, scaling, translation, and point dropout.",
            ],
            "1",
        ),
        Paragraph("Model Architectures", PDF_STYLES["H1Custom"]),
        Paragraph("Liquid Neural Network Inspired Model", PDF_STYLES["H2Custom"]),
        Paragraph(
            "The LNN model is a lightweight recurrent classifier inspired by liquid time-constant dynamics. It uses a learnable recurrent cell with a candidate state, an update gate, and a positive time constant, nudging the hidden state toward the candidate state at each time step.",
            PDF_STYLES["Body"],
        ),
        Paragraph("LSTM Baseline", PDF_STYLES["H2Custom"]),
        Paragraph(
            "The LSTM baseline uses the same input features, split, hidden dimension, epochs, batch size, and learning rate, making the comparison fair at assignment scale.",
            PDF_STYLES["Body"],
        ),
        pdf_table(
            ["Hyperparameter", "Value"],
            [
                ["Hidden dimension", nb_summary["hidden_dim"]],
                ["Batch size", nb_summary["batch_size"]],
                ["Epochs", nb_summary["epochs"]],
                ["Learning rate", nb_summary["learning_rate"]],
                ["Dropout", "0.2"],
                ["Loss function", "Cross-entropy loss"],
                ["Optimizer", "Adam"],
                ["Device", "CUDA GPU when available; CPU fallback"],
            ],
            [2.1, 4.2],
        ),
        Spacer(1, 8),
        Paragraph("Experimental Results", PDF_STYLES["H1Custom"]),
        pdf_table(
            ["Experiment", "Model", "Feature mode", "Best validation accuracy", "Test accuracy", "Test loss"],
            [
                ["EXP-01", "LNN", lnn["feature_mode"], f"{lnn_val * 100:.2f}%", f"{lnn_acc * 100:.2f}%", f"{lnn_loss:.4f}"],
                ["EXP-02", "LSTM", lstm["feature_mode"], f"{lstm_val * 100:.2f}%", f"{lstm_acc * 100:.2f}%", f"{lstm_loss:.4f}"],
            ],
            [0.75, 0.75, 0.95, 1.35, 1.1, 1.0],
        ),
        Spacer(1, 8),
        Paragraph(
            f"The LNN achieved the stronger result: {lnn_acc * 100:.2f}% test accuracy compared with {lstm_acc * 100:.2f}% for the LSTM baseline. The LNN also had better best validation accuracy and lower test loss. However, both models performed poorly in absolute terms, so the result should be interpreted as a baseline experiment showing the difficulty of the dataset.",
            PDF_STYLES["Body"],
        ),
    ]
    story.extend(pdf_figure(OUT_DIR / "lnn_loss_curve (1).png", "Figure 1. LNN training and validation loss over 30 epochs.", 5.9))
    story.extend(pdf_figure(OUT_DIR / "lnn_accuracy_curve.png", "Figure 2. LNN training and validation accuracy over 30 epochs.", 5.9))
    story.extend(
        [
            Paragraph("Classification Report Interpretation", PDF_STYLES["H2Custom"]),
            pdf_table(
                ["Metric", "Value"],
                [
                    ["Accuracy", f"{summary.get('accuracy', 0) * 100:.2f}% on {summary.get('support', 158)} test samples"],
                    ["Macro precision", f"{summary.get('macro_precision', 0):.2f}"],
                    ["Macro recall", f"{summary.get('macro_recall', 0):.2f}"],
                    ["Macro F1-score", f"{summary.get('macro_f1', 0):.2f}"],
                    ["Weighted precision", f"{summary.get('weighted_precision', 0):.2f}"],
                    ["Weighted recall", f"{summary.get('weighted_recall', 0):.2f}"],
                    ["Weighted F1-score", f"{summary.get('weighted_f1', 0):.2f}"],
                ],
                [2.2, 4.0],
            ),
            Spacer(1, 8),
            pdf_table(
                ["Predicted label", "Precision", "Recall", "F1-score", "Support"],
                [
                    [row["label"], f"{row['precision']:.2f}", f"{row['recall']:.2f}", f"{row['f1']:.2f}", str(row["support"])]
                    for row in clf["nonzero"]
                ],
                [1.3, 1.0, 1.0, 1.0, 1.0],
            ),
            Spacer(1, 8),
            Paragraph(
                "Only a small number of classes achieved non-zero F1-scores. Most classes show 0.00 precision, recall, and F1 because the test split contains very few samples per class and the model often predicts the wrong class.",
                PDF_STYLES["Body"],
            ),
        ]
    )
    story.extend(pdf_figure(OUT_DIR / "lnn_confusion_matrix.png", "Figure 3. LNN confusion matrix for labels present in the held-out test evaluation.", 5.5))
    story.extend(
        [
            Paragraph("Discussion", PDF_STYLES["H1Custom"]),
            Paragraph(
                "The LNN-style model performed better than the LSTM baseline in this run, but the margin is small in practical terms because the absolute test accuracy remains below 2%. The results are consistent with a highly under-sampled multi-class classification problem.",
                PDF_STYLES["Body"],
            ),
            pdf_bullets(
                [
                    "The stroke-trajectory representation is appropriate because handwriting is naturally sequential.",
                    "The xytd features include timing and stroke-group information.",
                    "The LNN architecture is lightweight and trainable in a Kaggle notebook environment.",
                    "The LSTM baseline confirms that the task is difficult under the current data conditions.",
                    "The low test accuracy reflects dataset size, class count, and splitting constraints.",
                ]
            ),
            Paragraph("Threats to Validity and Limitations", PDF_STYLES["H1Custom"]),
            pdf_bullets(
                [
                    "The dataset is too small for 349-way classification.",
                    "The split could not be fully stratified because several classes had too few examples.",
                    "Validation and test metrics are unstable when many classes have only one sample.",
                    "The LNN implementation is educational and liquid time-constant inspired, not a full continuous-time closed-form LNN.",
                    "Only one main feature mode and one hyperparameter setting are evaluated in the submitted run.",
                ]
            ),
            Paragraph("Recommended Future Work", PDF_STYLES["H1Custom"]),
            pdf_bullets(
                [
                    "Collect more handwriting samples per syllable from multiple writers and devices.",
                    "Begin with a smaller subset of frequent syllables before scaling to all 349 classes.",
                    "Use grouped or writer-aware splits to measure generalization.",
                    "Compare xy, xyt, xytd, and xytdv feature modes in a controlled log.",
                    "Try bidirectional LSTM, GRU, temporal CNNs, transformers, or hybrid sequence models.",
                    "Add top-k accuracy and class-balanced training methods.",
                ],
                "1",
            ),
            Paragraph("Conclusion", PDF_STYLES["H1Custom"]),
            Paragraph(
                "This assignment successfully built and evaluated a complete Burmese handwritten syllable recognition experiment using stroke-coordinate trajectories. The LNN-inspired recurrent model achieved better validation and test performance than the LSTM baseline, but the absolute performance remained very low because the dataset is extremely sparse for a 349-class problem. The strongest research conclusion is that the pipeline is technically valid and reproducible, while the data scale is not yet sufficient for reliable syllable recognition.",
                PDF_STYLES["Body"],
            ),
            Paragraph("Appendix A: Label Mapping Sample", PDF_STYLES["H1Custom"]),
            pdf_table(
                ["Raw label", "Encoded label", "Syllable text"],
                [[row["label_raw"], row["label_encoded"], row.get("syllable_text", "")] for row in label_mapping[:20]],
                [1.3, 1.3, 3.4],
            ),
            Spacer(1, 8),
            Paragraph(f"The complete label_mapping.csv file contains {len(label_mapping)} rows.", PDF_STYLES["Body"]),
        ]
    )

    pdf = SimpleDocTemplate(
        str(PDF_PATH),
        pagesize=letter,
        rightMargin=1 * inch,
        leftMargin=1 * inch,
        topMargin=0.85 * inch,
        bottomMargin=0.75 * inch,
        title="Assignment 3 Research Report",
        author="Htoo Thet Naung",
    )
    pdf.build(story, onFirstPage=add_page_number, onLaterPages=add_page_number)


if __name__ == "__main__":
    build_report()
    build_pdf()
    print(DOCX_PATH)
    print(PDF_PATH)
