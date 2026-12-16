"""Exact grants parser: fail closed on broad grants, role grants and grant option."""
import unittest
import rakurs_import_credentials_probe as p


class GrantsTests(unittest.TestCase):
    def test_exact_worker_columns(self):
        user="rakurs_import_worker"
        suffix=" TO `"+user+"`@`192.168.5.31`"
        def grant(priv,obj):
            return "GRANT "+priv+" ON "+obj+suffix
        def cols(names):
            return " ("+", ".join("`"+n+"`" for n in names.split(","))+")"
        values=[
            grant("USAGE","*.*"),
            grant("SELECT, UPDATE"+cols(p.JOB_UPDATE),"`rakurs`.`rakurs_import_jobs`"),
            grant("SELECT, INSERT"+cols(p.STEP_INSERT)+", UPDATE"+cols(p.STEP_UPDATE),
                  "`rakurs`.`rakurs_import_job_steps`")]
        self.assertEqual(p.grants(values,user),p.EXPECTED["worker"])
        self.assertNotEqual(p.grants(values+[grant("DELETE","`rakurs`.`rakurs_import_jobs`")],user),
                            p.EXPECTED["worker"])
        for bad in (values[0]+" WITH GRANT OPTION",
                    "GRANT `unexpected-role`@`%`"+suffix,
                    values[0].replace("192.168.5.31","%")):
            with self.assertRaises(ValueError):
                p.grants([bad],user)

    def test_exact_api_routine_privileges(self):
        user="rakurs_import_api"
        suffix=" TO `"+user+"`@`192.168.5.31`"
        lines=["GRANT USAGE ON *.*"+suffix]+[
            "GRANT EXECUTE ON PROCEDURE `rakurs`.`"+proc+"`"+suffix
            for proc in ("rakurs_import_job_mutate","rakurs_import_job_read")]
        self.assertEqual(p.grants(lines,user),p.EXPECTED["api"])


if __name__=="__main__":
    unittest.main()
