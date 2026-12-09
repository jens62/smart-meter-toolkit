<?php
// Copy to manual_db.php (gitignored, chmod 640, group = web server) and fill in the password
// of the read-only user created by create_meterview_user.sql.
return ["host" => "localhost", "user" => "meterview", "password" => "<password>", "database" => "<db_name>"];
