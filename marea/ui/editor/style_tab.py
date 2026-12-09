"""Style tab builder and handler for the Editor."""
from PySide6.QtGui import QAction, QFontDatabase
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLayout, QScrollArea, QWidget

from marea.engine.curves import FILLS
from marea.engine.motion import MODES as MOTION_MODES
from marea.ui import lang, theme
from marea.ui.editor._pkg import pkg_attr
from marea.ui.widgets import CoalescedAction, SliderRow, ToggleSwitch

MOTION_LABELS = {  # motion mode -> i18n key (resolved where shown)
    "auto": "style.motion.auto",
    "onda": "style.motion.wave",
    "rebote": "style.motion.bounce",
    "respira": "style.motion.breathe",
    "suave": "style.motion.soft",
    "clasico": "style.motion.classic",
}
assert set(MOTION_LABELS) == set(MOTION_MODES)
FILL_LABELS = {key: f"style.fill.{key}" for key in FILLS}  # fill style -> i18n key


def form_row(form: QFormLayout, key: str, field: "QWidget | QLayout") -> QLabel:
    """`form.addRow(label, field)` with a label that follows the UI language."""
    label = QLabel()
    lang.bind(label, key)
    form.addRow(label, field)
    return label


def section(key: str, switch: "QWidget | None" = None, first: bool = False) -> QWidget:
    """Header of a group of options: its title and, when the group has one, the switch that turns it on."""
    head = QWidget()
    row = QHBoxLayout(head)
    row.setContentsMargins(0, 0 if first else theme.SPACE[4], 0, 0)
    title = QLabel()
    title.setObjectName("Section")
    lang.bind(title, key)
    row.addWidget(title, 1)
    if switch is not None:
        lang.bind(switch, key, "setAccessibleName")
        row.addWidget(switch)
    return head


def build_style_tab(editor, reduces_motion_fn) -> QWidget:
    w = QWidget()
    form = QFormLayout(w)
    form.setContentsMargins(0, theme.SPACE[3], 0, 0)
    form.setVerticalSpacing(theme.SPACE[2])

    ed = editor
    ed._presets.build(form)

    form.addRow(section("editor.section.font"))
    ed.cmb_font = QComboBox()
    ed.cmb_font.addItem(lang.t("style.fontBundled"), "")
    lang.bind_fn(ed.cmb_font, "bundled", lambda: ed.cmb_font.setItemText(0, lang.t("style.fontBundled")))
    for fam in QFontDatabase.families():
        if not fam.startswith("@") and fam != "Inter Tight":
            ed.cmb_font.addItem(fam, fam)
    ed.cmb_font.currentIndexChanged.connect(ed._font_changed)
    form_row(form, "style.font", ed.cmb_font)
    ed.cb_band = ToggleSwitch()
    lang.bind(ed.cb_band, "style.band")
    lang.bind(ed.cb_band, "style.bandTip", "setToolTip")
    ed.cb_band.setChecked(ed.settings.value("layout/band", False, type=bool))
    form.addRow(ed.cb_band)
    ed.cmb_band_side = QComboBox()
    lang.bind_items(ed.cmb_band_side, [("style.bandBottom", "bottom"), ("style.bandTop", "top")])
    lang.bind(ed.cmb_band_side, "style.bandSide", "setAccessibleName")
    ed.cmb_band_side.setCurrentIndex(max(0, ed.cmb_band_side.findData(ed.settings.value("layout/band_side", "bottom"))))
    form.addRow(ed.cmb_band_side)
    ed.cmb_band_side.setVisible(ed.cb_band.isChecked())
    ed.cb_band.toggled.connect(ed.cmb_band_side.setVisible)
    ed.cb_band.toggled.connect(ed._band_changed)
    ed.cmb_band_side.currentIndexChanged.connect(ed._band_changed)

    form.addRow(section("editor.section.motion"))
    ed.cmb_motion = QComboBox()
    lang.bind_items(ed.cmb_motion, [(MOTION_LABELS[key], key) for key in MOTION_MODES])
    lang.bind(ed.cmb_motion, "style.motionTip", "setToolTip")
    ed.cmb_motion.currentIndexChanged.connect(ed._style_changed)
    form_row(form, "style.motionLabel", ed.cmb_motion)

    ed.cmb_fill = QComboBox()
    lang.bind_items(ed.cmb_fill, [(FILL_LABELS[key], key) for key in FILLS])
    lang.bind(ed.cmb_fill, "style.fillTip", "setToolTip")
    ed.cmb_fill.currentIndexChanged.connect(ed._style_changed)
    form_row(form, "style.fillLabel", ed.cmb_fill)
    ed.cb_classic = ToggleSwitch()
    lang.bind(ed.cb_classic, "style.classic")
    lang.bind(ed.cb_classic, "style.classicTip", "setToolTip")
    form.addRow(ed.cb_classic)
    # the damping of the lift spring: drawn reversed so right means more bounce
    wob_row = SliderRow(25, 100, 40, lambda v: f"{round((100 - v) / 0.75)} %")
    wob_row.slider.setInvertedAppearance(True)
    wob_row.slider.setInvertedControls(True)
    ed.sl_wob = wob_row.slider
    wob_label = form_row(form, "style.bounce", wob_row)

    def sync_classic(*_):
        """The original fill brings back its Bounce slider and sets the Fill style selector aside."""
        on = ed.cb_classic.isChecked()
        ed.cmb_fill.setEnabled(not on)
        wob_label.setVisible(on)
        wob_row.setVisible(on)

    ed.sync_classic = sync_classic
    ed.cb_classic.toggled.connect(sync_classic)
    ed.cb_classic.toggled.connect(ed._style_changed)
    wob_row.valueChanged.connect(ed._style_changed)
    sync_classic()

    amt_row = SliderRow(0, 150, 100, lambda v: f"{v} %")
    blur_row = SliderRow(0, 20, 10, lambda v: f"{v / 10:.1f}×")
    ed.sl_blur, ed.lb_blur = blur_row.slider, blur_row.label
    ed.sl_amt, ed.lb_amt = amt_row.slider, amt_row.label
    vib_row = SliderRow(0, 100, 50, lambda v: f"{v} %")
    lang.bind(vib_row.slider, "style.vibratoTip", "setToolTip")
    ed.sl_vib = vib_row.slider
    ed._style_sliders = (blur_row, amt_row, wob_row, vib_row)
    lift_row = SliderRow(50, 200, 100, lambda v: f"{v} %")
    soft_row = SliderRow(50, 200, 100, lambda v: f"{v} %")
    fast_row = SliderRow(0, 100, 45, lambda v: f"{v} %")
    ed.sl_wave_lift, ed.sl_wave_soft, ed.sl_wave_fast = lift_row.slider, soft_row.slider, fast_row.slider
    ed._style_sliders += (lift_row, soft_row, fast_row)
    for key, srow in (("style.expressiveness", amt_row), ("style.waveLift", lift_row), ("style.waveSoft", soft_row), ("style.waveFast", fast_row),
                      ("style.vibrato", vib_row), ("style.blur", blur_row)):
        form_row(form, key, srow)
        srow.valueChanged.connect(ed._style_changed)

    form.addRow(section("editor.section.details"))
    ed.cb_bloom, ed.cb_emph = ToggleSwitch(), ToggleSwitch()
    lang.bind(ed.cb_bloom, "style.bloom")
    lang.bind(ed.cb_emph, "style.emphasis")
    ed.cb_lead = ToggleSwitch()
    lang.bind(ed.cb_lead, "style.leadScroll")
    lang.bind(ed.cb_lead, "style.leadScrollTip", "setToolTip")
    for cb in (ed.cb_bloom, ed.cb_emph, ed.cb_lead):
        cb.setChecked(True)
        cb.toggled.connect(ed._style_changed)
        form.addRow(cb)

    ed.cb_spark = ToggleSwitch()
    spark_amt = SliderRow(0, 100, 70, lambda v: f"{v} %")
    spark_size = SliderRow(50, 200, 100, lambda v: f"{v / 100:.1f}×")
    ed.sl_spark, ed.sl_spark_size = spark_amt.slider, spark_size.slider
    ed._style_sliders += (spark_amt, spark_size)
    lang.bind(ed.cb_spark, "style.sparkle")
    lang.bind(ed.cb_spark, "style.sparkleTip", "setToolTip")
    ed.cb_spark.setChecked(True)
    ed.cb_spark.toggled.connect(ed._style_changed)
    form.addRow(ed.cb_spark)
    for key, srow in (("style.sparkleIntensity", spark_amt), ("style.sparkleSize", spark_size)):
        form_row(form, key, srow)
        srow.valueChanged.connect(ed._style_changed)

    ed.cb_haze = ToggleSwitch()
    haze_row = SliderRow(0, 150, 100, lambda v: f"{v} %")
    ed.sl_haze = haze_row.slider
    ed._style_sliders += (haze_row,)
    lang.bind(ed.cb_haze, "style.haze")
    ed.cb_haze.setChecked(True)
    ed.cb_haze.toggled.connect(ed._style_changed)
    form.addRow(ed.cb_haze)
    form_row(form, "style.hazeIntensity", haze_row)
    haze_row.valueChanged.connect(ed._style_changed)

    form.addRow(section("editor.section.accessibility"))
    ed.cb_reduce = ToggleSwitch()
    lang.bind(ed.cb_reduce, "style.reduce")
    ed.cb_reduce.setChecked(pkg_attr("system_reduces_motion", reduces_motion_fn)())
    ed.params.reduce = ed.cb_reduce.isChecked()
    lang.bind(ed.cb_reduce, "style.reduceTip", "setToolTip")
    ed.cb_reduce.toggled.connect(ed._style_changed)
    form.addRow(ed.cb_reduce)

    # a developer aid: it lives in the "⋯" menu next to the other effect tools (see export_bar)
    ed.cb_fxdebug = QAction(ed)
    ed.cb_fxdebug.setCheckable(True)
    lang.bind(ed.cb_fxdebug, "style.fxDebug")
    lang.bind(ed.cb_fxdebug, "style.fxDebugTip", "setToolTip")
    ed.cb_fxdebug.setVisible(False)
    ed.cb_fxdebug.toggled.connect(lambda _: ed._wordfx_sync())

    ed.fx_section = section("editor.section.experimental")
    ed.fx_section.setVisible(False)
    form.addRow(ed.fx_section)
    fx_row = SliderRow(0, 150, 100, lambda v: f"{v} %")
    lang.bind(fx_row.slider, "style.fxIntensityTip", "setToolTip")
    ed.sl_fx, ed.lb_fx, ed.fx_row = fx_row.slider, fx_row.label, fx_row
    form_row(form, "style.fxIntensity", ed.fx_row)
    ed.fx_row.setVisible(False)
    ed.fx_label = form.labelForField(ed.fx_row)
    ed.fx_label.setVisible(False)

    ed.cb_fxbg = ToggleSwitch()
    lang.bind(ed.cb_fxbg, "style.fxAdaptBg")
    lang.bind(ed.cb_fxbg, "style.fxAdaptBgTip", "setToolTip")
    ed.cb_fxbg.setChecked(ed.settings.value("wordfx/adapt_bg", True, type=bool))
    ed.cb_fxbg.setVisible(False)
    ed.cb_fxbg.toggled.connect(lambda v: (ed.settings.setValue("wordfx/adapt_bg", v), ed._wordfx_sync()))
    form.addRow(ed.cb_fxbg)

    ed.cb_kin_start = ToggleSwitch()  # shown only while Kinetic typography is on (experimental)
    lang.bind(ed.cb_kin_start, "style.kineticOnStart")
    lang.bind(ed.cb_kin_start, "style.kineticOnStartTip", "setToolTip")
    ed.cb_kin_start.setChecked(ed.settings.value("wordfx/kinetic_on_start", False, type=bool))
    ed.cb_kin_start.setVisible(False)
    ed.cb_kin_start.toggled.connect(lambda v: (ed.settings.setValue("wordfx/kinetic_on_start", v), ed._wordfx_sync()))
    form.addRow(ed.cb_kin_start)

    ed._fx_action = CoalescedAction(16, ed._wordfx_sync, ed)
    fx_row.valueChanged.connect(lambda _v: ed._fx_action.schedule())
    fx_row.sliderReleased.connect(ed._fx_action.flush)

    scroll = QScrollArea()  # con el panel de Corrientes la pestaña ya no cabe sin desplazarse
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setWidget(w)
    return scroll
