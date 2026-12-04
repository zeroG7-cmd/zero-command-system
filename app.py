import mimetypes
import os
import sys

from flask import Flask, render_template

# Windows machines sometimes have a stale/wrong registry association for
# .js (some other installed app can overwrite it), which makes Python's
# mimetypes guesser - and therefore Flask's static file serving - report
# .js files as the wrong Content-Type. Regular <script> tags tolerate
# that, but <script type="module"> is strictly validated per the HTML
# spec and refuses to execute at all if the MIME type isn't a JS type -
# which is exactly why the 3D room's module script was silently doing
# nothing. Registering it explicitly overrides whatever the OS guesses.
mimetypes.add_type('application/javascript', '.js')

from modules.research_development import (
    get_total_tests,
    get_passed_tests,
    get_failed_tests,
    get_recent_tests
)

from modules.zerogravity import (
    get_survey_summary
)

from modules.operator import operator_bp
from modules.operator_hud import operator_hud_bp
from modules.research_development import rnd_bp
from modules.operator_learning import operator_learning_bp
from modules.learning_events import learning_events_bp
from modules.operator_execution import bp as operator_execution_bp
from modules.operator_flights import bp as operator_flights_bp
from modules.tasks import bp as operator_tasks_bp
from modules.simulation_control import bp as simulation_control_bp
from modules.operator_fitness import operator_fitness_bp
from modules.operator_journal import operator_journal_bp
from modules.operator_analytics import operator_analytics_bp
from modules.operator_achievements import operator_achievements_bp
from modules.operator_challenges import bp as operator_challenges_bp
from modules.shadow import shadow_bp
from modules.business_office import business_office_bp
from modules.home_brief import home_brief_bp
from modules.lab_reports import bp as lab_reports_bp
from flask import redirect, url_for


def _resource_base_path() -> str:
    """Where templates/ and static/ actually live.

    Under a normal `python app.py` run that's just this file's own folder.
    Under a PyInstaller-frozen build, this file is unpacked inside the
    bundle at runtime, so `__file__` no longer points at the real repo -
    sys._MEIPASS is PyInstaller's stand-in for "the bundle's root" and is
    where --add-data drops templates/static. See desktop/README.md.
    """
    if getattr(sys, "frozen", False):
        return sys._MEIPASS
    return os.path.dirname(os.path.abspath(__file__))


_BASE_PATH = _resource_base_path()

app = Flask(
    __name__,
    template_folder=os.path.join(_BASE_PATH, "templates"),
    static_folder=os.path.join(_BASE_PATH, "static"),
)

# Register the Operator workspace routes.
app.register_blueprint(operator_bp)
app.register_blueprint(operator_hud_bp)
app.register_blueprint(operator_learning_bp)
app.register_blueprint(learning_events_bp)
app.register_blueprint(rnd_bp)
app.register_blueprint(operator_execution_bp)
app.register_blueprint(operator_flights_bp)
app.register_blueprint(operator_tasks_bp)
app.register_blueprint(simulation_control_bp)
app.register_blueprint(operator_fitness_bp)
app.register_blueprint(operator_journal_bp)
app.register_blueprint(operator_analytics_bp)
app.register_blueprint(operator_achievements_bp)
app.register_blueprint(operator_challenges_bp)
app.register_blueprint(shadow_bp)
app.register_blueprint(business_office_bp)
app.register_blueprint(home_brief_bp)  # GET /home/brief - the home screen speech bubble
app.register_blueprint(lab_reports_bp)  # /lab/* - Digital Lab > Reports & Evidence (Dec 3)

@app.route("/")
def home():
    # Zero Command home world (19 Nov 2026 brief): templates/home_world.html +
    # static/js/home_world.js. Data comes from /home/layout, /home/brief and
    # /operator/api/summary (modules/home_brief.py, modules/operator.py).
    return render_template("home_world.html")


@app.route("/home/legacy")
def home_legacy():
    # The earlier HQ cross-section page that used to be "/", kept reachable.
    return render_template(
        "home.html",
        tests_completed=get_total_tests(),
        passed=get_passed_tests(),
        failed=get_failed_tests(),
        recent_tests=get_recent_tests()
    )


@app.route("/tasks")
def legacy_tasks_redirect():
    return redirect(url_for("operator.dashboard") + "#train/ops", code=302)

@app.route("/zerogravity")
def zerogravity_dashboard():
    # The HQ "zeroGravity Office" room links here. The Office (business
    # module, modules/business_office.py) replaced the old survey-only page,
    # so send it there. The old page stays reachable at /zerogravity/legacy.
    return redirect(url_for("business_office.office"), code=302)


@app.route("/zerogravity/legacy")
def zerogravity_legacy():
    return render_template(
        "workspaces/zerogravity/dashboard.html",
        survey=get_survey_summary()
    )


if __name__ == "__main__":
    # The Werkzeug reloader re-execs the process via sys.executable +
    # sys.argv, which makes no sense once this is a frozen .exe with no
    # script path to re-exec - so debug/reload switches off automatically
    # in the bundled build, and stays on for normal `python app.py` dev.
    app.run(host="127.0.0.1", port=5000, debug=not getattr(sys, "frozen", False))
