-- NEXT56 synthetic actors and single package for the isolated trade fixture.
INSERT INTO `llmall-user`.`user` (id,username,password,pay_password,status,balance)
VALUES
 (5601,'next56-fixture-buyer1','$2a$10$OZk7o1YZx8zKd15t7yIYaexCmWmRtIwsyV9nyL6Bp56qXcJSehlye','$2a$10$w8OQd1hDI4hFoiz8U7z5uu52DgG8CE2HPPvmq/j8C1yW9UTRvAPai',1,100000),
 (5602,'next56-fixture-buyer2','$2a$10$OZk7o1YZx8zKd15t7yIYaexCmWmRtIwsyV9nyL6Bp56qXcJSehlye','$2a$10$w8OQd1hDI4hFoiz8U7z5uu52DgG8CE2HPPvmq/j8C1yW9UTRvAPai',1,100000),
 (5603,'next56-fixture-owner','$2a$10$OZk7o1YZx8zKd15t7yIYaexCmWmRtIwsyV9nyL6Bp56qXcJSehlye','$2a$10$w8OQd1hDI4hFoiz8U7z5uu52DgG8CE2HPPvmq/j8C1yW9UTRvAPai',1,100000);
INSERT INTO `llmall-shop`.shop_staff (shop_id,user_id,role) VALUES (101,5603,'OWNER');
INSERT INTO `llmall-item`.item (id,shop_id,type,name,price,stock,status) VALUES (560101,101,2,'NEXT56 synthetic package',6800,100,1);
