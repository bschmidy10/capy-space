"""Routes for Recently deleted and saved "Do it for me" recipes.

GET  /api/recently-deleted                    ?kind=moment|clip|chat   the items, newest first
POST /api/recently-deleted/restore            {"id"}                   put one back
POST /api/recently-deleted/delete             {"id"}                   delete one now, for good
POST /api/recently-deleted/empty              {"confirm":"DELETE"}     delete everything here now

GET  /api/agent/recipes                                                saved recipes
POST /api/agent/recipes/save                  {"run_id","name"}        save the finished, verified run
POST /api/agent/recipes/run                   {"id","careful"?}        start the recipe (still asks before each change)
POST /api/agent/recipes/rename                {"id","name"}
POST /api/agent/recipes/delete                {"id"}

Both are behind the lock (myrecall.LOCKED_PATHS). `app` reads myrecall's module globals, as in the other route files.
"""
from contextlib import closing

import history as historydb
import recentlydeleted
import recipes

NOT_HANDLED = object()


def _int(value):
    if type(value) is not int or value <= 0:
        raise ValueError("Choose an item.")
    return value


def get(h, u, qs, env, app):
    if u.path == "/api/recently-deleted":
        kind = qs.get("kind", [None])[0] or None
        try:
            with historydb.grant(env.utilities["grant_id"]), closing(app.db()) as c:
                return h._json({"items": recentlydeleted.items(c, app.decrypt, app.FRAMES, kind=kind),
                                "keep_days": recentlydeleted.KEEP_DAYS})
        except historydb.Locked:
            return h._json({"locked": True}, 423)
        except ValueError as e:
            return h._json({"error": str(e)}, 400)
    if u.path == "/api/agent/recipes":
        return h._json({"recipes": recipes.list_recipes(app.DATA, app.decrypt)})
    return NOT_HANDLED


def post(h, u, body, env, app):
    if u.path.startswith("/api/recently-deleted/"):
        action = u.path.removeprefix("/api/recently-deleted/")
        try:
            with historydb.grant(env.utilities["grant_id"]), closing(app.db()) as c:
                if action == "restore":
                    return h._json(recentlydeleted.restore(
                        c, _int(body.get("id")), data=app.DATA, frames=app.FRAMES, encrypt=app.encrypt,
                        decrypt=app.decrypt, check=historydb.check, invalidate=app.VEC.invalidate))
                if action == "delete":
                    return h._json({"deleted": recentlydeleted.purge(c, _int(body.get("id")), app.FRAMES)})
                if action == "empty":
                    if body.get("confirm") != "DELETE":
                        return h._json({"error": "Confirm DELETE to empty Recently deleted."}, 400)
                    return h._json({"deleted": recentlydeleted.empty(c, app.FRAMES)})
                return h._json({"error": "unknown action"}, 404)
        except historydb.Locked:
            return h._json({"locked": True}, 423)
        except recentlydeleted.Unavailable as e:
            return h._json({"error": str(e)}, 409)
        except ValueError as e:
            return h._json({"error": str(e)}, 400)
    if u.path.startswith("/api/agent/recipes/"):
        action = u.path.removeprefix("/api/agent/recipes/")
        try:
            if action == "save":
                import agent
                run = agent.CURRENT
                if run is None or body.get("run_id") != run.run_id:
                    return h._json({"error": "Run the task again, then save it."}, 409)
                return h._json(recipes.save_run(app.DATA, run.public(), body.get("name"), app.encrypt, app.decrypt))
            if action == "run":
                recipe = recipes.get(app.DATA, body.get("id"), app.decrypt)
                run = app.start_agent(recipe["task"], env.cfg, env.embedder, bool(body.get("careful")),
                                      recipe=recipe["steps"])
                recipes.mark_run(app.DATA, recipe["id"], app.encrypt, app.decrypt)
                return h._json(app.agent_status(env.cfg, run))
            if action == "rename":
                return h._json(recipes.rename(app.DATA, body.get("id"), body.get("name"), app.encrypt, app.decrypt))
            if action == "delete":
                return h._json(recipes.delete(app.DATA, body.get("id"), app.encrypt, app.decrypt))
            return h._json({"error": "unknown action"}, 404)
        except KeyError:
            return h._json({"error": "That recipe is no longer saved."}, 404)
        except ValueError as e:
            return h._json({"error": str(e)}, 400)
    return NOT_HANDLED
