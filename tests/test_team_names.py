import unittest

from slipbot.team_names import canonical_college_names, full_college_names


class CanonicalCollegeNameTests(unittest.TestCase):
    def test_school_and_mascot_becomes_the_school(self):
        self.assertEqual(canonical_college_names("24.5 georgia tech yellow jackets"),
                         "24.5 georgia tech")
        self.assertEqual(canonical_college_names("ml auburn tigers"), "ml auburn")
        self.assertEqual(canonical_college_names("ml pittsburgh panthers"), "ml pittsburgh")

    def test_unique_mascot_alone_becomes_the_school(self):
        self.assertEqual(canonical_college_names("24.5 yellow jackets"), "24.5 georgia tech")
        self.assertEqual(canonical_college_names("u52.5 gators/longhorns"), "u52.5 florida/texas")

    def test_pro_and_shared_nicknames_are_left_alone(self):
        self.assertEqual(canonical_college_names("ml panthers"), "ml panthers")
        self.assertEqual(canonical_college_names("ml tigers"), "ml tigers")
        self.assertEqual(canonical_college_names("ml wildcats"), "ml wildcats")

    def test_a_mascot_inside_another_schools_name_is_left_alone(self):
        # Jacksonville State are also the Gamecocks.
        self.assertEqual(canonical_college_names("ml jacksonville state gamecocks"),
                         "ml jacksonville state gamecocks")
        self.assertEqual(canonical_college_names("ml gamecocks"), "ml south carolina")
        self.assertEqual(canonical_college_names("u52.5 gators/longhorns", lone_mascots=False),
                         "u52.5 gators/longhorns")

    def test_aliases_spell_out_the_school(self):
        self.assertEqual(canonical_college_names("ml kansas st"), "ml kansas state")
        self.assertEqual(canonical_college_names("-3.5 uconn"), "-3.5 connecticut")
        self.assertEqual(canonical_college_names("ml pitt"), "ml pittsburgh")

    def test_longer_school_names_are_not_cut(self):
        self.assertEqual(canonical_college_names("ml kansas state wildcats"), "ml kansas state")
        self.assertEqual(canonical_college_names("ml kansas jayhawks"), "ml kansas")
        self.assertEqual(canonical_college_names("ml texas a&m aggies"), "ml texas a&m")


class FullCollegeNameTests(unittest.TestCase):
    def test_school_is_written_with_its_mascot(self):
        cases = {
            "ml rice": "ml rice owls",
            "24.5 baylor": "24.5 baylor bears",
            "ml rice owls": "ml rice owls",
            "24.5 yellow jackets": "24.5 georgia tech yellow jackets",
            "u52.5 missouri/ole miss": "u52.5 missouri tigers/ole miss rebels",
            "ml kansas st": "ml kansas state wildcats",
            "ml pitt": "ml pittsburgh panthers",
            "-3.5 uconn huskies": "-3.5 connecticut huskies",
            "ml miami (oh)": "ml miami (oh) redhawks",
            "ml houston cougars": "ml houston cougars",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(full_college_names(source), expected)

    def test_names_that_may_not_be_the_college_team_are_left_alone(self):
        for text in ("ml houston", "ml liberty", "ml miami", "ml panthers", "kansas city",
                     "south carolina state", "ml jacksonville state gamecocks",
                     "1+ hr rice", "ben rice 1+ hr", "u5.5 braves/phillies"):
            with self.subTest(text=text):
                self.assertEqual(full_college_names(text), text)

    def test_full_names_still_match_older_school_only_rows(self):
        for text in ("ml rice", "u52.5 missouri/ole miss", "ml kansas state"):
            with self.subTest(text=text):
                self.assertEqual(canonical_college_names(full_college_names(text)), text)


if __name__ == "__main__":
    unittest.main()
