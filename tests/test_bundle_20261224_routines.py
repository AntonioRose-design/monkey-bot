import unittest
from app.agent_loop import goal_for, rank_candidates, run_ooda
from app.routines.flyer_common import _nest_ready

class Img: width=1080; height=1920
class Machine: last_frame=Img()

def obs(text, regions, fp):
    return {"text":text,"regions":regions,"fingerprint":fp,"scene":"nest_hud"}

class BundleFixTests(unittest.TestCase):
    def test_badge_never_tap_target(self):
        o=obs("Mail Claim",[{"label":"notification_badge","source":"notification_badge","left":10,"top":10,"width":20,"height":20}],"a")
        o["universal_badges"]=[{"label":"notification_badge","left":10,"top":10,"width":20,"height":20}]
        self.assertEqual(rank_candidates(o,goal_for("base_rewards"),set()),[])

    def test_step_limit_is_failure(self):
        frames=[obs("Mail inbox Claim",[{"label":"Claim","left":100+i*10,"top":100,"width":80,"height":40}],str(i)) for i in range(20)]
        it=iter(frames)
        r=run_ooda(goal_for("base_rewards"),observe=lambda: next(it),
                   act=lambda c,ch: next(it),scroll=lambda c: None,back=lambda c,ch: next(it))
        self.assertFalse(r.success); self.assertEqual(r.reason,"step_limit_reached")

    def test_nest_ready_with_power_text(self):
        regions=[{"label":l,"top":1800,"height":40} for l in ("Quests","Bag","Mail","Alliance")]
        self.assertTrue(_nest_ready(Machine(),"Commander Power 3.3B",regions))
        self.assertFalse(_nest_ready(Machine(),"System Alliance Reports",regions))

if __name__=="__main__": unittest.main()
